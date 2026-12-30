# Testing Rules

## Purpose

Tests verify contracts and prevent boundary drift.

Prefer data-in/data-out tests of one Domain meaning or observable boundary contract.
Give a rule only the typed inputs it consumes; do not build an entire workflow to obtain one record.
When a rule needs no I/O, keep it independent of repositories and test it without mocks.
Use a behavioral fake only for an external Port the tested responsibility actually calls.
Private helper names, keyword forwarding, object layout, and incidental call order are not behavioral contracts.

Keep fixture dependencies within the tested responsibility.
A selection test needs ingestion records, not Organizations, evidence proposals, or a rendered Wiki.
An integration test can span components when their connection is the claim; isolate its storage setup from narrow tests.
Use captured, validated boundary inputs when the upstream producer is outside that claim.
Share expensive setup or a validated read-only snapshot for cases with the same starting state.
Give each test isolated mutable state and retain fresh intake in tests that prove it.
Keep fixtures with their owning tests and share only for concrete consumers; never load a test module from another repository.
A preserved behavior keeps its assertions through private refactoring.
A changed input or persistence contract can require updating its owning fixture without rewriting unrelated test expectations.

Use fixtures at real boundaries.

Fixtures must be internally coherent unless the fixture name identifies it as a negative fixture.

Treat repeated mocking as a coupling smell.

Happy-path fixtures must be internally coherent.

Negative fixtures must name the failure class.

Negative fixture tests must assert the exact failure.

Port contract tests use Application Layer fake Ports and Adapter tests for the same contract.

## Evidence at the changed boundary

Choose the narrowest responsibility boundary that proves the changed contract.
When a change connects components, prove that connection through its real caller and receiving component.
Keep separate responsibilities in complementary tests; use an assembled test when their interaction is the claimed behavior.
Substitute external responses at existing Ports or tool boundaries without replacing the connection being claimed.
Assert observable meaning, state, and effects rather than private decomposition or incidental ordering.
An unchanged function can still be affected by changed imports, initialization, shared state, or cleanup ownership.
Before the full gate, follow changed shared preparation and transition owners into their real consumers,
including existing refusal and teardown paths, and run the corresponding focused checks.
Use the [Check Plan](../CHECK_PLAN.md#affected-consumers-before-the-full-gate); do not add a duplicate suite.

For changes to ingestion coverage or its validation, pair two checks in the first focused run.
Replay a valid policy-ordered subset of retained paragraphs through the real reader.
Exercise closure separately and verify it rejects incomplete coverage.

Ask: what reachable implementation fault could pass this test while violating its acceptance claim?
Strengthen the proof only when that counterexample defeats the claim.
An unrelated timeout must not satisfy a provider-failure assertion, and a fresh export must not stand in for rebuilding existing output.
Confirm that a defect regression reaches the affected boundary and fails its intended observable postcondition.
Fixture setup failures do not establish that defect.
Use a focused negative control when reading leaves that uncertain.
This reasoning belongs beside the existing criterion or test, not in another report or mandatory mutation framework.

When touching a feature or adding a regression, map the tests that reach the changed behavior if their overlap could affect what you keep.
Identify a realistic fault each test would catch and keep the least costly test that proves each behavior.
Keep tests for distinct boundary guarantees, including refusal and rollback, even when they execute the same code.
Before retiring an overlapping test, verify that a retained test catches a realistic fault in that behavior.
Explain any net growth or retirement in the existing handoff.
Use test line counts, fixture and mock dependencies, meaningful runtime measurements, and the files a future change would touch.

Reuse existing regressions for preserved behavior and independently established expected values.
Stop adding tests when the changed contracts have discriminating evidence and affected regressions pass.
Broaden or repeat checks only for subsequent changes, failures, or a concrete uncovered risk; required final checks still apply.
Passing a narrow test establishes its boundary claim, not an unexecuted operator journey.

## Domain Core Tests

Domain Core tests use data-in/data-out assertions.

Domain Core tests do not use Adapters.

Domain Core tests verify validation rules, status transitions, and confidence semantics.

## Adapter Tests

Adapter tests use fixtures.

Adapter tests verify tool-native shape mapping.

Adapter tests verify error behavior at the tool boundary.

Adapter tests do not weaken Domain Core rules.

Adapter tests prove deterministic invalid input fails fast.

Adapter tests prove the Adapter satisfies its Application Layer Port contract.

## Pipeline Tests

Pipeline tests run against disposable Ledger and Archive fixtures.

Pipeline tests verify canonical state changes.

Pipeline tests verify generated files when the Pipeline writes files.

Pipeline tests verify ProvenanceActivity records.

Pipeline tests that create accepted Ledger records verify cross-record references.

Pipeline tests verify derived state can rebuild from the Ledger and Archive.

Pipeline tests verify record-type dispatch fails on unsupported record types.

## Briefing Tests

Briefing tests verify visible text.

Briefing tests verify Source IDs through structured citation registry data.

Briefing tests verify EvidenceTarget IDs through structured citation registry data.

Briefing tests verify analytic inference labels.

Briefing tests verify changed state against the previous Briefing.

Briefing tests verify the orthogonal Briefing sections use numbered citations when source-backed.

Briefing tests verify citation numbers resolve through structured registry data.

Briefing tests must not require agents to parse Markdown to resolve citations.

Briefing tests verify default human-facing Markdown does not expose raw canonical Domain IDs.

## Bug Fix Rule

Every bug fix adds or updates the narrowest test that proves the fix.

Every boundary validation bug adds a negative test that proves invalid deterministic input cannot enter accepted state.

## Done Checks

Use `docs/CHECK_PLAN.md` for task-level verification.

## Capability Evidence

Follow [Pipeline Improvement](pipeline-improvement.md#evidence-and-claims) when interpreting test and assessment results.
Characterization tests lock in existing behavior before a refactor.
A reproduced defect requires a failing regression rather than preserving the defect as expected behavior.
Structural or grammar assertions alone do not prove that an Assertion preserves complete source meaning.
For semantic corrections, test required content and a counterexample that exposes truncation or over-capture.
Exercise the production boundary that the operator uses; substitute external outputs through validated fixtures.
Distinguish synthetic construction tests, captured-input regressions, failure-injection tests, and independently assessed cases.
Do not seed the intended outcome or accepted prerequisites to claim that the ingestion-to-review path works.
Existing accepted-state fixtures remain valid for narrower tests that explicitly declare that starting state.

Use captured-input replay before fresh ingestion for deterministic changes when the retained boundary is sufficient.
Tie live-run and timing claims to the tested revision and declared protocol.
Record agent-assisted assessment separately from human effort.
Preserve reviewed expectations and historical evidence according to their declared contracts.
Passing the suite does not waive an unmet product acceptance gate.
