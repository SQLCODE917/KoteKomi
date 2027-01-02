# Extraction runtime profiles

## Decision

The operator selects the staged extraction model with one top-level TOML setting.
Keep `runtime_profile = "lm-studio"` as the default.
Select `runtime_profile = "openai"` only for material the operator may send to OpenAI.
The built-in LM Studio and OpenAI profiles share a 16,384-token context budget and reserve 2,048 output tokens by default.
Declare an explicit native llama-server profile for staged extraction through a local llama.cpp server.

The Pipeline resolves the profile, constructs the Adapter and supplies generation settings to ingestion and standalone previews.
The Application Layer uses the existing `ModelTaskRuntime` and readiness Ports.
The Application Layer owns the exact answer grammar and the checks that bind an answer to a Source.
The Domain, Ledger, Archive, embeddings and specialized models keep their current responsibilities.

## Execution

LM Studio retains the configured model, seed 17, temperature zero and two-token Event answers.
The OpenAI Adapter pins [GPT-5.4 mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini) to `gpt-5.4-mini-2026-03-17`.
It sends a plain string to the Responses API with reasoning effort `none`, `store: false` and an explicit output limit.
For short Event answers the Pipeline allows 16 output tokens and retains the single-character parser.
The model snapshot and generation settings distinguish execution records across providers.

The OpenAI Adapter reads `OPENAI_API_KEY` from the process environment and accepts only the official HTTPS endpoint.
Readiness checks the pinned model through the Models API.
Token counting sends the rendered input to `/v1/responses/input_tokens`, even when the budget later blocks generation.
The Adapter caches up to 128 counts by exact count-envelope digest for the lifetime of the runtime.
The formatted digest identifies the public model and input envelope.
OpenAI controls its internal template.
The receipt records actual response usage separately from admission estimates.

The Adapter checks the admitted task before sending a generation request.
It rejects redirects, incomplete output, unexpected model identities and unsupported settings.
Each HTTP operation has a deadline.
Failures expose a bounded diagnostic and never trigger an implicit retry or provider switch.
When a provider failure stops a budgeted run, later dispatch refusals carry the original safe diagnostic.
An IngestionRun that exits during automatic extraction records that cause and its completion time.
Committed paragraph checkpoints and the outstanding generation reservation remain available.

For HTTP 429, diagnostics name the failed operation and a recognized [OpenAI error code](https://developers.openai.com/api/docs/guides/error-codes).
A specific code takes precedence over the broader error type.
The Adapter reports `unknown` when it cannot identify a safe reason and never prints the provider message.
Check the indicated credit or spending limit before rerunning a quota failure.

## Native llama-server on the local workstation

Before launch, resolve the exact native profile, binary path and loader environment used by the launch.
Verify the binary and GGUF SHA-256 against their approved pins. With that same environment and binary,
run `llama-server --version` and `llama-server --list-devices`; a missing expected device blocks launch
even if the listing exits zero. This probe loads no model and sends no inference request.
Correct a proven loader or setup failure before starting; do not count it as a semantic RED or retry a generation.

Start a fresh `llama-server` process from that exact file on a literal loopback address, with one slot
and the pinned build and chat template. Keep the GGUF file unchanged until the run ends.
Restart from the verified file whenever replacing the file or changing the launch configuration.
The Adapter verifies the disk file and checks the server's reported path, alias, build and template.
A prelaunch device listing does not attest to the loaded weights, template or server readiness.

Example profile for an 8,192-token context. Replace the model alias, path,
SHA-256 values and exact `build_info` string with the pins for your launch.
Hash the active `chat_template` string from `/props` as UTF-8 without an added newline.

```toml
runtime_profile = "native-4090"

[runtime_profiles.native-4090]
adapter = "llama_server"
endpoint = "http://127.0.0.1:8081"
model = "local-extraction"
context_tokens = 8192
max_output_tokens = 512
timeout_seconds = 300

[runtime_profiles.native-4090.llama_server_native]
weights_path = "/absolute/path/to/model.gguf"
weights_sha256 = "<64 lowercase hex digits>"
template_sha256 = "<64 lowercase hex digits>"
build_info = "<exact build_info from /props>"
```

Run `uv run kotekomi --config kotekomi.toml model status --format json` before ingestion.
The Adapter uses `/apply-template` and `/tokenize` for measurement and sends the admitted token IDs to `/completion`.
The 512-token output reserve and 256-token safety margin leave 7,424 input tokens when both context limits are 8,192.
The receipt records the full input count. llama-server can separately report newly evaluated and cached tokens.

Readiness, each input preparation, and generation each get a separate `timeout_seconds` budget shared by their HTTP exchanges.
Generation includes the final `/props` check and `/completion` response.
The staged ModelRun elapsed time includes both admission and execution.
The recorded deadline is the configured execution-phase budget.
After a transport timeout the server may still be finishing the request. Check that the slot is idle before choosing to rerun.
The Adapter sends one completion per admitted attempt, with proxies, redirects, retries and provider fallback disabled.

## Token measurement diagnostics

Enable DEBUG on the `kotekomi.token_measurement` logger to inspect token counts.
For example, run the normal CLI with the dedicated logger enabled:

```bash
uv run python -c 'import logging; from kotekomi_pipelines.cli import entrypoint; logging.basicConfig(format="%(message)s"); logging.getLogger("kotekomi.token_measurement").setLevel(logging.DEBUG); entrypoint()' --config kotekomi.toml ingest example.pdf --url https://example.test/source
```

Each JSON diagnostic identifies the purpose, runtime scope, model, tokenizer and format.
It records digests of the logical and measured inputs, status, cache disposition and count elapsed time.
The diagnostic excludes input text, provider response details and credentials.
A cache miss with an error does not establish that an HTTP request was sent.

Context planning uses the fit measurement when saving the same rendered bytes.
Independent manifest verification still measures those bytes again.
OpenAI retains its bounded runtime-local cache and guards each provider request.
LM Studio still uses its loaded SDK tokenizer and separately measures the model-formatted request.
The offline production-path probe found no repeated HTTP count envelope, so there is no cross-runtime cache.

## Verification and rollback

Run the [focused checks](CHECK_PLAN.md#extraction-runtime-profiles) before enabling live generation.
One synthetic verb classification checks credentials, admission, execution and parsing.
It supplies no estimate of extraction quality or equivalence to a local model.
For a quality comparison, keep the same labeled inputs and scoring rules across profiles and report each model identity separately.
Restore the previous profile to return subsequent runs to its configured Adapter.
Changing the setting cannot retract prompts already sent.
