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

Before activating a paid GitHub Actions harness, run `actionlint` on the exact rendered workflow.
Resolve each external action's full commit pin in its intended repository.
Pass the planned smoke without credentials using the same checkout, inputs, and pinned assets as the paid run.
Gate the credentialed step on the successful no-key preflight.

## Start, wait and recover

1. Choose a bounded deadline and define success before starting.
   Use the existing command or workflow and a fresh disposable output location for local checks.
   Pin the applicable checkout, Source, retained receipts and candidate census from current evidence.
   Pin the model, runtime, destination and authorized call or spend cap.
   Before reserving a model, verify ordinary source capture yields the intended nonempty Work, and check the serializer, resolved native launch and resource/route guards inside the actual isolated environment without sending a task.
   Do not reuse a previous run's filenames as authority.
   For full local-suite shards, use the [Check Plan](../CHECK_PLAN.md) command
   `./scripts/verify.sh shard <name>`.
   Before the first expensive offline suite, preflight the pinned dependencies and model assets its scope requires.
   Include the declared Docling layout or TableFormer assets only when the suite exercises them.
   Docling requests the complete snapshot for each model it opens.
   Fetch each required snapshot at its declared revision before running Docling offline.
   Hugging Face rejects incomplete snapshots offline when its cache contains the repository tree.
   If an input is missing, record the environment blocker, provision the approved pinned input and rerun the same scope.
   Split local checks that accumulate large fixtures into serial groups with separate scratch directories.
   Compare collected pytest node IDs so the groups cover the original selection exactly once.
2. Start once. Retain the exact tested SHA, environment profile, actual runner arguments,
   configuration, resolved tool paths and outcome.
   Preserve and correct a proven zero-send/no-start preflight failure; that is not an inference retry or a behavioral RED.
   Report the actual resolved tool and configuration identity rather than an intended environment.
   Treat an uncertain launch under step 5.
   Charge actual sends and elapsed time against the agreed limits, including failed sends.
   Report failures and skips separately with their reasons.
   Missing optional measurements are unmeasured, not zero. Keep JUnit output if the runner emits it.
   Record the run identifier for jobs that provide one.
   Use ordinary logs outside the checkout or the GitHub run link.
   Preserve raw logs and test results at distinct artifact paths from derived summaries, outside each group's scratch directory before reclaiming its disposable state.
   Retain the pinned assets for subsequent groups.
3. Prefer a completion notification or a blocking wait with a timeout.
   If only status queries exist, use spaced checks with backoff under the same deadline.
   Continue independent work while waiting. Avoid busy loops.
4. Verify durable product closure and the observed worker exit independently; a CAPTURED IngestionRun with abnormal exit is an operational failure even though capture succeeded.
   Preserve the first available exception or diagnostic before cleanup; record unavailable evidence explicitly rather than retrying blindly.
   For owned resources, stop producers and join their workers before releasing their dependencies.
   Keep later cleanup and persistence failures separate.
   If a batch failure stays unexplained after an isolated pass, reproduce its order and shared state.
   For suspected clock regressions, capture wall and monotonic timestamps at the failing transition.
   Verify a known repair against the same fault before proposing another.
   Correct within scope and rerun affected checks. Count retries against the agreed limits.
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
For a paid probe, record the tested SHA, scope, sanitized result, spend bound, and next decision in the handoff.
For extraction probes, identify the last verified outcome, such as a fresh unreviewed packet or a pending ProposedChange for an Assertion from [recomposition after review](../operator-ingestion.md#6-explicit-recomposition).
Keep secrets and private Source text out of the handoff.
Link the GitHub Actions run as supporting evidence.

## Retrospective

For every task lasting more than one hour, include a brief retrospective in the existing handoff.
At every retrospective, re-evaluate the guidance used.
Retire obsolete or unnecessary guidance to history, consolidate or rewrite guidance that misled the work, and retain guidance that the evidence shows is effective.
Use raw logs, test results, or run links to ground consequential decisions, surprises, and rework.
Compare decisions with the evidence available at the time and explain justified deviations.
Keep unresolved hypotheses separate from findings and name the evidence that would resolve them.

For each proposed action, name the owner, give Fibonacci points and the main complexity driver, and state a pass or fail criterion.
Record adopted changes in Git and link each action to its disposition in Git or the existing tracker.
Link Pipeline follow-up in the [active backlog](https://github.com/SQLCODE917/KoteKomi/issues/67).
Use the [velocity ledger](https://github.com/SQLCODE917/KoteKomi/issues/82) for accepted points and timing.
Distinguish scoped local delivery from adopted points, revised estimates from rework, and development from gate elapsed time.
Do not infer improved velocity from an unmeasured comparison.

Fix the underlying tool, code, or fixture when it addresses the cause.
For a likely recurrence or serious failure, change the smallest instruction that would alter the next decision.
State its scope and keep it in one authoritative home.
Keep one-off findings in the existing handoff.

## Durable Evidence

Use an existing lifecycle record as the correlation key.

Use `IngestionRun` for user ingestion.

Use `AnalysisRun` and `AnalysisItemAttempt` for analysis work.

Use `ModelRun` for model invocation diagnostics.

Use `ExtractionStageTrace` for exact extraction stage input and output.

Use Hybrid Pipeline receipts and coverage reports for document closeout.

Hybrid phase IDs, ordering, and executed-output status are defined with the Application Layer's receipt model. [Hybrid document orchestration](../../packages/application/src/kotekomi_application/hybrid_document_orchestration.py)

After a paragraph receipt is bound to its Run, live and saved inspection both show the receipt's recorded phase status and diagnostics. [Inspection profile](../../packages/application/src/kotekomi_application/ingestion_inspection.py)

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
