# Agent Guidelines for KoteKomi

## Purpose

Build KoteKomi as a local-first intelligence ledger and Briefing generator.

Optimize for explicit boundaries, narrow state, testable records, and easy review.

Prefer simple code over clever abstractions.

Prefer explicit data contracts over inferred behavior.

## Product Progress

Evaluate the whole Document against [whole-Document assessment](docs/agent/pipeline-improvement.md#whole-document-assessment).
Resume work from [the ordered intelligence ledger backlog](https://github.com/SQLCODE917/KoteKomi/issues/67).
Record evidence links, remaining gaps and the next action there when a slice closes.
Record experiment results in [the experiment ledger](https://github.com/SQLCODE917/KoteKomi/issues/69).
Record accepted points and timing in [the velocity ledger](https://github.com/SQLCODE917/KoteKomi/issues/82).
[The closed whole-Document tracker](https://github.com/SQLCODE917/KoteKomi/issues/47) preserves historical baselines, decisions and handoffs.
Engineering checks establish implementation correctness; they do not alone establish usable intelligence.
Choose work by its expected contribution to the complete operator workflow, across Pipeline stages.
Prefer a bounded production correction over further diagnosis once enough evidence exists to implement it safely.

Follow [Pipeline Improvement](docs/agent/pipeline-improvement.md) for capability work, Pipeline changes, experiments, and Agile packages.
That policy governs work selection, evidence claims, iteration limits, and completion decisions.
It does not replace Domain Core rules, declared human approval gates, or an accepted package's targets.

## Read Order

Before changing code, read:

1. This file.
2. The nearest package-level `AGENTS.md`, when it exists.
3. The task-specific file in `docs/agent/`.
4. `docs/2026-07-08-KoteKomi.md`.
5. `docs/CHECK_PLAN.md` before finishing the task.

## Development Workflow

Follow the command from the operator action through its callers, typed inputs and results, decisions,
persistence, and consumers. [Follow the Command](docs/agent/implement-tdd-workflow.md#follow-the-command)
Whenever code is touched, progressively straighten that feature's command path and keep a focused,
executable discoverability check for its real command and single decision owner (reuse one if it already covers the path).

Use [Implementing a TDD](docs/agent/implement-tdd-workflow.md) for ordinary PR work.
The Agile package evolves with code on the same branch.
Its explicit behavior changes supersede earlier TDD requirements for that behavior.
Workflow documents and historical Harness TDDs do not impose task/run bookkeeping on ordinary development.
The package defines binding outcomes and constraints; the implementing agent owns discovery and contract-preserving adaptation.
Use the workflow's [discovery rules](docs/agent/implement-tdd-workflow.md#understand-and-adapt) to distinguish a changed requirement from a corrected implementation proposal.

Once the operator authorizes an objective, the implementing agent plans, implements, verifies and fixes the work within scope.
Run routine checks without further permission, including long checks and CI follow-up.
Follow [Long-Running Operations](docs/agent/long-running-operations.md) for execution, deadlines, recovery and access limits.
Bind local checks to the [tested checkout](docs/agent/implement-tdd-workflow.md#implement-and-verify).
Use [PR verification](docs/agent/implement-tdd-workflow.md#long-checks-and-ci) for the full-suite result.

The agent independently reads Sources, records expected intelligence and checks the local model's work.
The operator reviews whole Documents against the resulting Ledger in user acceptance testing (UAT) and decides adoption.
Keep agent assessments separate from operator judgments and accepted Ledger state.
Preserve explicit review gates, scope limits and the operator's merge decision.

Product operations still retain their declared Ledger and Archive evidence.
Development check logs do not need a new product record or lifecycle record.
Use existing typed product inspection commands for product state.
Create a shared helper when real callers need it, not to anticipate hypothetical workflows.

## Task Routing

| Task | Read |
|---|---|
| any human-facing communication | [Self-Contained Communication](docs/agent/self-contained-communication.md) |
| writing a TDD | `docs/agent/writing-tdds.md`, `docs/agent/documentation-style.md` |
| changing documentation | `docs/agent/documentation-style.md` |
| changing Domain Core | `docs/agent/domain.md`, `docs/agent/architecture.md`, `docs/agent/testing.md` |
| changing Application Layer | `docs/agent/architecture.md`, `docs/agent/domain.md`, `docs/agent/testing.md` |
| adding an Adapter | `docs/agent/adapters.md`, `docs/agent/architecture.md`, `docs/agent/testing.md` |
| adding a Pipeline | `docs/agent/pipelines.md`, `docs/agent/testing.md` |
| changing model behavior | `docs/agent/model-runtime.md`, `docs/agent/domain.md`, `docs/agent/testing.md` |
| changing Briefing output | `docs/agent/domain.md`, `docs/agent/pipelines.md`, `docs/agent/output-format.md`, `docs/agent/testing.md` |
| changing exporters | `docs/agent/adapters.md`, `docs/agent/domain.md`, `docs/agent/testing.md` |
| changing tests | `docs/agent/testing.md` |
| changing exact Event arguments | [Exact argument interpretation](docs/agent/exact-argument-interpretation.md), `docs/agent/testing.md` |
| implementing a TDD | `docs/agent/implement-tdd-workflow.md`, `docs/agent/testing.md` |
| capability work, Pipeline changes, experiments, or Agile packages | `docs/agent/pipeline-improvement.md` |
| diagnosing PDF authoritative text | `docs/agent/pdf-authoritative-text-fidelity.md`, `docs/agent/adapters.md`, `docs/agent/testing.md` |
| long work, CI verification, or post-run inspection | `docs/agent/long-running-operations.md` |
| Cloud worker assignment, recovery, or publication | [Cloud workflow](docs/agent/cloud-workflow.md) |

## Authority Order

When files conflict, use this order:

1. `docs/2026-07-08-KoteKomi.md`
2. accepted TDDs in `docs/`
3. `packages/domain`
4. `schemas/*.schema.json`
5. `packages/application`
6. `packages/adapters`
7. `packages/pipelines`
8. `prompts/*.md`
9. fixtures and generated examples

Update the higher-authority file first.

Then update dependent files.

## Project Status

KoteKomi is greenfield and pre-release.

No API, schema, file format, database shape, prompt, or Pipeline output is a published contract.

When design and old code conflict, update the old code.

When design and stale fixture data conflict, regenerate the fixture data.
Regenerate derived fixtures from the approved contract, not from the implementation's new output.
Reviewed semantic expectations and frozen evidence follow their declared review process.

Prefer clean breaking changes over compatibility code.

Delete superseded code in the same change.

Do not add migration logic, compatibility shims, fallback branches, dual-read paths, dual-write paths, deprecation markers, or parallel legacy implementations unless a TDD requires them.
Retire superseded writers. Preserve the exact reader of immutable historical evidence while that evidence governs review or provenance.

## Architecture Rule

Dependencies point inward.

```text
Pipelines -> Application Layer -> Domain Core
Adapters -> Application Layer -> Domain Core
Domain Core -> no external package
```

The Domain Core must not import Adapter code, database code, model runtime code, web scraping code, vector index code, graph library code, or Markdown rendering code.

The Application Layer defines Ports.

Adapters implement Ports.

Pipelines compose Application Layer use cases.

## Boundary Validation Rule

Domain Core records and Application Layer DTOs are the source of truth for boundary shape.

The Intelligence Viewer is an in-repository downstream client of KoteKomi's typed inspection DTOs.
KoteKomi owns those DTOs and their semantic decisions.
Check the real Viewer when changing a DTO it consumes, and update both sides in the same change for an intentional break.

At every Port, Adapter, and Pipeline boundary, parse inbound structured values through the declared Domain Core record or Application Layer DTO.

Serialize outbound structured values from the declared Domain Core record or Application Layer DTO.

Deterministic project-owned boundaries must fail fast on invalid shape, missing required references, or impossible state.

Do not silently drop, repair, coerce, skip, or clean up invalid deterministic values.

Accepted Ledger writes must validate both Domain Core record shape and cross-record references before commit.

Only non-deterministic outputs, such as local model output, can enter explicit recovery paths.

Recovery must be visible as rejection, quarantine, a validation error, or a reviewable ProposedChange.

Do not convert invalid model output into accepted state.

## Code Quality Rules

Treat locality of change as a product priority.
Keep each business decision with one owner and make its inputs, precedence and reasons for holding work visible.
When a change crosses modules, check for repeated decisions and reuse a typed interpretation where semantics agree.
Preserve independent checks at trust boundaries.
Characterize behavior before splitting long functions and verify preserved results after each change.
Keep tests beside their feature's tests. Use small local inputs and avoid importing unrelated test modules.
Exercise multiple components together when their interaction is the behavior under test.
Track repeated analysis and affected modules when evaluating cleanup. Claim token savings only from measurements.

Application Layer use cases own domain decisions, status transitions, and transaction intent.

Adapters translate, validate, persist, and load records.

Adapters do not decide Domain meaning, review outcomes, or repair policy.

Public Application Layer use cases use explicit input and result DTOs.

Each accepted Ledger state change creates or references a ProvenanceActivity.

Required accepted-state invariants live in Domain Core validation or Application Layer reference validation.

Record-type dispatch must cover every supported Domain Core record type explicitly or fail.

Nontrivial boundary mappings use named mapping functions.

The Ledger and Archive store canonical state.

Graph projections, vector indexes, Briefings, and exports are derived state.

Derived state must be rebuildable from the Ledger and Archive.

Happy-path fixtures must be internally coherent.

Malformed fixtures must be named as negative fixtures and assert the exact failure.

## Canonical Terms

Use the canonical terms in `docs/agent/domain.md`.

Use architectural roles from `docs/agent/hexagonal-architecture-vocabulary.md`.

Do not introduce synonyms for canonical terms.

Before drafting any human-facing communication, TDD, documentation, or Agile package, follow the Domain Language Audit in `docs/agent/domain-language-audit.md`.

## Check Plan

`docs/CHECK_PLAN.md` is the verification checklist.

Run the applicable checks before finishing a task.

Update `docs/CHECK_PLAN.md` when a new contract needs a repeatable verification step.

## Done Means

A change is done when applicable checks pass.
For capability work, also distinguish implementation verification, demonstrated capability, and the package target under [Pipeline Improvement](docs/agent/pipeline-improvement.md#completion-and-retention).
Passing engineering checks alone does not complete a capability package.

Done includes:

- formatting passes
- lint passes
- typecheck passes
- relevant tests pass
- fixtures match current contracts
- documentation matches current contracts
- no naming drift
- no dead code
- no accidental coupling

## Output Formatting

Use `docs/agent/output-format.md` for implementation summaries.

Report tests run and tests not run.
