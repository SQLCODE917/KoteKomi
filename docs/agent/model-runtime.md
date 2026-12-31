# Model Runtime Rules

## Purpose

Models propose structure and draft text.
The Ledger owns canonical state.

## Runtime Targets

Support macOS on Apple Silicon.

Support WSL/Ubuntu with NVIDIA GPU.

Initial runtime Adapters:

- llama-server on macOS Apple Silicon through `LlamaServerModelRuntime`
- native llama-server on a local GPU through `LlamaServerModelRuntime` with explicit profile pins
- Ollama on WSL/Ubuntu NVIDIA through `OllamaModelRuntime`
- LM Studio through `LMStudioModelRuntime` for staged local extraction
- OpenAI through `OpenAIModelRuntime` for opt-in staged extraction

## Runtime Profiles

Pipelines select an explicit named runtime profile from configuration. They do
not infer the operating system, GPU, server, or installed model.

| Profile | Adapter | Default model | Context window |
|---|---|---|---|
| `lm-studio` | LM Studio | `qwen2.5-14b-instruct` | 16,384 |
| `openai` | OpenAI Responses | `gpt-5.4-mini-2026-03-17` | 16,384 |
| `macbook` | llama-server | `Qwen/Qwen3-14B-GGUF:Q4_K_M` | 16,384 |
| `wsl-4090` | Ollama | `qwen3:30b-a3b-instruct-2507-q4_K_M` | 16,384 |

Staged extraction defaults to `lm-studio`.
The `macbook` and `wsl-4090` profiles support status checks only.
An explicit native llama-server profile can also execute staged extraction.
See [Extraction runtime profiles](../2026-12-12-extraction-runtime-profiles.md) for native launch requirements and the implications of sending Source text to OpenAI.
The Pipeline resolves a profile into `ModelExecutionConfig` before it constructs an Adapter.
A fixture-backed runtime is only an explicit test override; it is not a runtime fallback.

Later runtime Adapters:

- MLX-backed Adapter
- vLLM Adapter

## Model Roles

Use separate model roles.

| Role | Responsibility |
|---|---|
| embedding model | create vectors for Document chunks |
| extraction model | propose Assertions and EvidenceTargets |
| reconciliation model | propose entity matches |
| synthesis model | draft Briefings and analytic summaries |
| reranker model | rank retrieved evidence |

## Specialized Model Resources

Specialized models use pinned Resource Installations under the shared user data directory.

Install those resources only through:

```bash
uv run kotekomi model resources install
```

Inspect them without network access through:

```bash
uv run kotekomi model resources status
```

The install command owns every model download and the isolated ReFinED Python environment.

The ReFinED installer validates the complete pinned dependency graph before model loading.

A runtime-only ReFinED repair reuses an existing resource tree only after digest validation.

Normal ingestion validates every required installation before it writes canonical state.

Normal GLiNER loading uses its managed model and tokenizer files with local-only loading.

Normal ReFinED loading uses its managed Python environment with downloads disabled.

Normal Stanza analysis uses its managed English EWT files with downloads disabled.
HP-4 retains native XPOS and UD feature strings with the exact Source token and the versioned metadata policy.
These annotations supply evidence about syntax and form, not a semantic decision about realized occurrence.
Historical traces that lack these fields remain exact; KoteKomi does not reconstruct them.

Normal QANom analysis uses its managed classifier and lexical files with local-only loading.

Do not add runtime model downloads to an Adapter or Pipeline.

### Optional predicate and argument specialist

Ordinary ingestion may use an already installed HanLP 2.1.9 English ModernBERT
SRL checkpoint through its isolated Python environment. Set the following local
configuration explicitly; absence of the table disables the specialist.

```toml
[hanlp]
python_executable = "/path/to/isolated/python"
model_directory = "/path/to/local/hanlp-checkpoint"
hf_home = "/path/to/isolated/transformer-cache"
device = "cpu" # or cuda:0 on a suitable local GPU
timeout_seconds = 120
```

The configured worker must have the pinned HanLP, torch and transformers versions.
No runtime download, fallback or global installation occurs. The six required
managed resources retain their existing installation/status workflow; this optional
resource is validated by its explicit configuration and worker handshake.
The document policy manifest pins its model, tokenizer, runtime, worker and device
identity. HP-4 batches the retained Source sentence windows once, keeps raw typed
observations, and passes exact native predicate token IDs to the existing bounded
Event authority. HP-6 reprojects those observations into versioned candidate receipts
without asking the specialist again. Unsupported, omitted or unreconciled trigger
roles remain in the source-bound candidate evidence. HP-6 uses named occurrence
authority and retained predicate/argument spans to bind one exact literal statement;
source order, complete coverage, and quotation closure are checked before the
existing presentation, support, and NLI judgments. Temporal and manner evidence travel verbatim.
The retained parser can corroborate the exact attachment of the native temporal span to the outer predicate.
Presentation still requires the exact bound time; a mismatched returned selector holds rather than changing the Source span.
Literal predicate auxiliaries and their native morphology remain candidate evidence until occurrence authority is established.
If neither existing source binding nor the specialist
provides a complete object, one uniquely locatable remaining literal object may
receive the existing bounded role selector; only its exact source selection is
eligible for qualification. Missing multiple roles, competing spans, or absent
selection remain held. HP-10 consumes the already verified native role receipt,
not another specialist call: a parser descriptor attached to one selected person
can nominate a role assignment. It retains the exact title and separately bound
organization (only when the named organization is source-explicit), through the
existing standing-fact qualification and NLI. Held and pending use the same role
evidence and existing source-review view; no candidate becomes an accepted edge.
Candidate geometry does not establish semantic roles or constitute qualified Assertions.
An existing unconditional source-only Event route carries its exact candidate/token
proof and does not allocate a model task or run. HP-9 retains prior human review
only when the exact EventMention, full evidence and meaning, and independently
deterministic prior route are verified. Execution IDs alone are not semantic
identity; changed scope or model-owned decisions remain distinct.
A missing or malformed configured worker reports
an automatic-extraction failure rather than silently reusing a specialist-off
Paragraph Receipt. The local worker's offline settings are not an OS network sandbox.

The [Model Resource readiness TDD](../2026-09-04-specialized-model-resource-readiness.md)
defines the complete contract.

## Model Output Rules

Model output creates ProposedChange records.

Model output does not create accepted Assertions directly.

Prompt output shape must match the current ProposedChange schema.

Prompt changes that affect output shape require fixture updates.

Model output must preserve Source and Document references.

Model output must preserve EvidenceTarget text when it proposes Source-backed Assertions.

Model output is non-deterministic.

ModelRuntime Adapters parse model output through Application Layer DTOs before returning it.

Invalid model output must fail validation before it becomes a ProposedChange.

Recovery from invalid model output must be explicit.

Allowed recovery paths are rejection, quarantine, validation errors, or reviewable ProposedChange records.

ModelRuntime Adapters must not silently repair, drop, coerce, skip, or clean up invalid model output.

ModelRuntime Adapters must not write accepted state.

## Token Alternative Normalization

An LM Studio `top_logprobs` position can return duplicate identical `(token, bytes)` entries.

The Application Layer DTO requires distinct token alternatives.

The LM Studio Adapter normalizes each position's alternatives before it parses them through the DTO.

Normalization sorts the alternatives in canonical order and keeps the highest-probability occurrence of each exact token-and-bytes identity.

Normalization never changes an emitted token, a probability, or the returned alternative count.

On the frozen R5 Transfer Gold, the normalized runtime recorded one answer and one Selection Probability Receipt per Held-out Event.

The recorded run scored a 0.0 exact-set score, zero ok Events, 53 selection-error Events, and 37 boundary-miss Events.

A boundary-miss Event holds a Gold fragment that has no exact-span constituent in the Event inventory.

## Task Deadlines

`ModelExecutionConfig.timeout_seconds` is a total wall-clock deadline for a
generation phase. The phase budget covers all its HTTP exchanges and streaming
output cannot extend it. Native llama-server uses separate phase budgets for
readiness, input preparation and generation.

The LM Studio task Adapter uses the streaming `/v1/responses` endpoint so it
can enforce that deadline while the model is producing output. On expiry it
closes the client connection, discards partial output, and raises
`ModelRuntimeDeadlineExceeded`. The Application Layer records the attempt as
`RUNTIME_FAILED`; it does not retry implicitly or create ProposedChanges from
partial output.

Readiness and embedding requests remain ordinary bounded HTTP requests. Their
request timeout is not a model-task execution deadline.

Every ModelRun stores three application-owned diagnostics: measured elapsed
milliseconds, configured deadline milliseconds, and an optional first-response
event latency. LM Studio supplies the last value from its SSE stream; a runtime
without such an event records `null`. These diagnostics describe execution,
not source evidence or model confidence.

The Application Layer measures elapsed time with a monotonic clock. When the
UTC clock moves backwards, it computes completion from the UTC start and the
measured elapsed time. The durable ModelRun retains the actual observation as
`observed_wall_completed_at` inside its execution diagnostics. The read-only
diagnostics view continues to display the canonical completion time.

Use `kotekomi model runs --format json` to inspect durable diagnostics. It is a
read-only view and must not expose prompts, raw model output, or source text.

## Input Admission

A ready `ContextManifest` is not permission to invoke a model after a Pipeline adds
task-local instructions, candidate catalogs, or other task material.

Before every staged LM Studio invocation:

1. Compose the complete logical request.
2. Select the configured, already-loaded model.
3. Apply that model's prompt template through the supported LM Studio SDK.
4. Count the formatted request with that loaded model's tokenizer.
5. Read the loaded model's context length.
6. Let the Application Layer compare the count plus reserved output and safety
   margin with the lower of configured and loaded context limits.

The Application Layer persists that decision as `ModelInputAdmission` on the
`ModelRun`. A blocked attempt uses `input_blocked`, records
`runtime_invoked=false`, and has no execution receipt or output artifact.

Do not estimate production admission with whitespace-separated words. Do not
silently load a different model, truncate the request, reduce the output reserve,
or continue when inspection fails. The generation Adapter rechecks the loaded
model immediately before transport.

The configured maximum output token count is a runtime ceiling and the default
ContextManifest reserve. A pinned bounded task may request a smaller positive
output limit when its complete finite answer vocabulary has been verified under
the configured tokenizer. Admission may conservatively retain the larger
ContextManifest reserve. The LM Studio Adapter must reject a task limit above the
configured ceiling.

The SDK-formatted count and Responses `usage.input_tokens` are different token
domains. The former is the admission authority for context occupancy. The latter
is runtime-reported API accounting. Preserve and label both; do not require them
to be equal and do not introduce a fixed correction factor between them. Bind the
response through model identity, generation settings, and the exact logical-input
digest instead.

The [Runtime Input Admission TDD](../2026-09-04-runtime-input-admission.md)
defines this contract.

## Prompt Rules

### Task design and verification

Design the model task as part of the ordinary operator workflow, not as a stand-alone benchmark.
Start from the missing [whole-Document outcome](pipeline-improvement.md#whole-document-assessment), actual Source, and retained execution records.
Identify the smallest unresolved judgment that changes that outcome.

1. Adopt established specialists and tools instead of adding Source-specific linguistic recognizers.
   The Application Layer owns feasibility, stable IDs, exact Source selectors, counts, provenance, validation, and write authorization.
   Reuse verified inputs and decisions from earlier stages instead of asking a model to rediscover them.
   Specialists supply evidence; they do not authorize Assertions.
   This separates proposal from independent verification, as in [SayCan](https://arxiv.org/abs/2204.01691) and [LLM-Modulo](https://arxiv.org/abs/2402.01817).
2. Supply a compact typed request containing the decision, allowed alternatives, and evidence that distinguishes them.
   Give alternatives comparable fields, the same shape, and stable referenced IDs.
   Distinguish unknown or stale evidence from confirmed absence.
   Keep only context that the decision needs; see [DSPy](https://arxiv.org/abs/2310.03714) and [context engineering](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents).
3. Require the simplest valid typed answer, including abstention when evidence is insufficient.
   The owning use case verifies allowed choices, Source support, and the actual persisted result independently.
   Leave unsupported or ambiguous meaning held; do not manufacture correctness or bypass human review.
4. Check semantic invariance under independent changes to alternative order, identifiers, and equivalent wording or answer grammar where these can bias selection.
   Check sensitivity by changing decision-bearing evidence while leaving the alternatives unchanged.
   Include source-disjoint positive and adverse cases, stale evidence, and genuine ambiguity.
   [Option-order](https://aclanthology.org/2024.findings-naacl.130/) and [option-ID](https://arxiv.org/abs/2309.03882) bias make a valid-looking answer insufficient.
5. Establish an attainable baseline from independently assessed Source meanings and a suitable reference before increasing model capability.
   Compare the same requests, model settings, and assessed outcomes; measure tokens and calls.
   Verify the complete operator result, not only the selected alternative.
   Prefer improving the task to blind reruns, new frameworks, or model tournaments; see [agent evaluations](https://www.anthropic.com/research/demystifying-evals-for-ai-agents).
   Apply [completion and retention](pipeline-improvement.md#completion-and-retention) to adopt independently verified gains and revise obsolete guidance from the evidence.

### Prompt contracts

Prompts live in `prompts/` and use canonical terms from `docs/agent/domain.md`.
Prompts request structured output when a Pipeline consumes the output.
They distinguish Source report confidence from world truth confidence and label analytic inference explicitly.
