# Long-Running Operations

## Execution authority

The implementing agent runs the checks for an authorized objective using existing permissions and tools.
Duration, remote execution and the absence of a background runner do not require a human start.
This replaces routine start and monitoring instructions in older designs.
Preserve explicit human assessments, live-run restrictions and approval gates.

| Work | Who acts |
|---|---|
| Focused tests, static checks, captured-input replay and isolated reproductions | The agent runs them, inspects results and fixes failures within scope. |
| Full PR suite | GitHub Actions runs it. The agent [verifies the current PR](implement-tdd-workflow.md#long-checks-and-ci). |
| Live inference or fresh ingestion | The agent runs it within the authorized inputs, destination, runtime and spending limits. |
| Source interpretation and comparison | The agent assesses the Source independently, preserves uncertainty and reports omissions and unsupported claims. |
| Whole-Document UAT, disputed product semantics and adoption | The operator decides. The agent prepares evidence and records the decision. |

Prefer captured inputs and disposable state for development.
Keep private inputs within approved environments and credentials out of logs and PRs.
Obtain missing authorization before spending money, disclosing inputs externally or changing accepted records in the operator’s Ledger.
Access to a secret grants no additional authority.

## Start, wait and recover

1. Choose a bounded deadline and define success before starting.
   Use the existing command or workflow and a fresh output location for local checks.
2. Start once. Retain the tested revision, command or workflow, log location and outcome.
   Record the run identifier for jobs that provide one.
   Use ordinary logs outside the checkout or the GitHub run link.
3. Prefer a completion notification or a blocking wait with a timeout.
   If only status queries exist, use spaced checks with backoff under the same deadline.
   Continue independent work while waiting. Avoid busy loops.
4. Inspect the terminal status and expected outputs before claiming success.
   Diagnose a failure, correct it within scope and rerun affected checks.
   Count retries against the agreed limits.
5. On interruption or timeout, look up the original operation by identifier before considering a retry.
   A wait timeout leaves the result unknown unless the runner confirms termination.
   Never duplicate an uncertain write or paid invocation.

If observation must stop, report the revision, run link or identifier, last known status and remaining check.
Resume from that run at the next opportunity.
Promise automatic follow-up only if a notification can resume the work.

## Operation handoff

Exhaust authorized execution paths before asking the operator to run a command.
If only the operator can access a machine or input, isolate that step.
Supply the exact command, expected paths, success criteria and a bounded status check.
Request only the missing result or access, then resume verification yourself.
Keep secrets and private Source text out of the handoff.

### Supervised Cloud work

The supervisor assigns one writer, a branch, a starting commit, a deadline and spending limits.
The worker checks for a clean tree and compares the branch and full commit SHA with the assignment and remote.
Reconcile unexpected commits before writing.
The [Cloud trial](https://github.com/SQLCODE917/KoteKomi/blob/160735011ba3a1dd07ffc2e1828969a15d5520e9/docs/agent/cloud-recovery-trial.md) tested an independent restart from a pushed checkpoint.
Recovery after a crash remains unproven.

Commit each tested change separately.
Recheck the branch and remote tip before pushing normally to the assigned branch.
A failed required check blocks publication and merge.
Diagnose it offline and publish only a tested, authorized correction for rechecking.

After the final push, confirm the remote SHA matches the tested commit and the tree is clean.
Finish all write operations and release ownership in the handoff.
Record the full SHA, local results, hosted continuous integration (CI) link and status, UTC release time and next action.
If no run appears, report that gap and the branch link.
The supervisor owns hosted checks through completion and verifies the [current PR before merge](implement-tdd-workflow.md#long-checks-and-ci).

The supervisor checks the original task by ID before assigning another writer.
Require terminal status and confirm that no worker operation remains pending.
Silence or an uncertain push keeps ownership blocked.
Once confirmed, the next writer can start disjoint work while hosted CI runs.

Use the handoff to explain one consequential decision against the evidence available then.
Keep one-off lessons there.
Change shared guidance only for recurring problems or serious risks, and state how to check the change.

## Durable Evidence

Use an existing lifecycle record as the correlation key.

Use `IngestionRun` for user ingestion.

Use `AnalysisRun` and `AnalysisItemAttempt` for analysis work.

Use `ModelRun` for model invocation diagnostics.

Use `ExtractionStageTrace` for exact extraction stage input and output.

Use Hybrid Pipeline receipts and coverage reports for document closeout.

The Ledger stores typed status, identity, digest, and reference fields.

The Archive stores raw model output, stage evidence, receipts, and coverage reports.

`ProvenanceActivity` records accepted Ledger changes.

Derived diagnostics do not become accepted Ledger state.

## Inspection Boundary

Inspection commands are read-only.

Default inspection commands return bounded summaries.

Default summaries exclude Source text, prompts, and raw model output.

An explicit trace command can return exact `ExtractionStageTrace` input and output.

Inspection commands validate every referenced record and digest before returning it.

Inspection commands fail when referenced evidence is missing or inconsistent.

Do not infer correlation from timestamps or directory order.

Do not discover one run by parsing human-readable logs.

## Product inspection commands

Use `kotekomi ingestions show <run-id> --format json` as an ingestion completion probe.

Use `kotekomi ingestions artifacts <run-id> --format jsonl` to inspect evidence identities.

Use `kotekomi model runs --ingestion-run <run-id> --format json` for model diagnostics.

Use `kotekomi extraction traces --ingestion-run <run-id> --format jsonl` for exact stage traces.
