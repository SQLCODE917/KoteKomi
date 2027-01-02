# Implementing a TDD

## Work on one PR

The PR and its branch are the unit of work.
Read its Agile package, current discussion, and the package-level instructions before editing.
Check the assigned branch before writing and keep one writer per checkout.
The implementing agent owns discovery, implementation choices, code, tests, package corrections, and a concise review request.
The reviewer challenges the observable result, preserved owners, and evidence at the changed boundaries.
The operator decides product tradeoffs, accepts UAT, and merges.

The Agile package owns the authorized outcome and scope.
The active TDD states binding contracts: observable behavior, decision ownership, authorization, identity, and required bounds.
Private decomposition, intermediate representations, work order, and fixture arrangement are proposals unless a stated contract requires them.
The operator decides changes to the promised outcome and binding contracts; implementation choices remain with the implementing agent.
Git history preserves earlier specifications and implementations.

Routine work needs no Task Manifest, specification pin, Harness run, amendment command, receipt commit, promotion record, or scorecard.
Older Harness commands and their historical evidence are not prerequisites for this workflow.
Older TDD workflow requirements are superseded by this guide; their product behavior and regression tests remain useful.
Do not run two orchestration listeners against the same agent conversation.

## Follow the Command

Start with the operator action and follow its actual callers through the visible result and finalization.
Identify the typed inputs and results, who decides, and what the Ledger or Archive retains.
Follow consumers that reopen the saved state or rescue previously held or excluded candidates, and callers that finalize the operation.
Check affected interfaces and a failure that could invalidate the change, such as cancellation.
For an atomic write, inject a late failure and verify that all its effects roll back.
Stop when the affected owners, contracts, and next safe step are clear.
Record any consequential unknowns with the verification result.
No separate codebase map or investigation report is required.

Make the smallest behavior-preserving refactor along the affected command path whenever code is touched.
Keep a focused executable architecture check proving that an exact command/domain search key locates one semantic owner and that the actual callers reach it.
Reuse an existing check when it already protects the feature; test discoverability and ownership, not total grep matches, file counts or arbitrary line limits.
When a command prepares then applies a decision, keep pure typed preparation in one owner and effects in another.
Carry verified values forward and reuse the exact preparation when applying it.
Revalidate that preparation inside the owning write transaction and at other trust boundaries.
A changed versioned decision must bind the manifest pin, retained outcome and actual originating trace, including held or failed outcomes.
Preserve exact historical replay.
Reuse [fixture setup](testing.md#purpose) for cases with the same starting state and keep each case isolated.
Retain checks for distinct failures. Compare repeated reads, calls, or fixture setup time before and after.
Leave already-aligned code alone and record larger or riskier corrections in the existing tracker.

From the repository root, trace `kotekomi ingest` by searching for its dispatch, callers, and definitions.

```sh
git grep -n -F -e 'args.command == "ingest"' -e 'run_ingestion_workflow(' \
  -e 'run_user_ingestion(' -e 'CompleteIngestionRunErrorInput(' \
  -e 'complete_ingestion_run_as_error(' -e 'show_user_ingestion(' -e 'inspect_ingestion(' \
  -- packages/pipelines/src packages/application/src
```

Follow the workflow into `run_user_ingestion` and the typed failure write.
Then follow `kotekomi ingestions show` to see how `inspect_ingestion` reads the saved run.

## Understand and adapt

Expand the investigation when it could change the implementation decision or required evidence.

When evidence contradicts a proposal, trace the affected boundary and make the smallest contract-preserving correction.
Update the owning design section on the same branch, cite the source or test behind the correction, and continue.
Correcting an inaccurate assumption does not authorize changing existing behavior or weakening acceptance criteria.
A different private design, another affected module, or a missing fixture is not by itself a reason to stop.
Ask the operator when a discovery requires changing authorized scope, promised behavior, decision ownership, permissions, or another binding contract.
Also ask when unresolved ambiguity prevents a safe in-scope next step; continue independent authorized work meanwhile.
Do not introduce a duplicate implementation or broken intermediate step solely to preserve the proposed work order.

## Implement and verify

Use [Testing Rules](testing.md#evidence-at-the-changed-boundary) to select evidence for the promised behavior.
Capture a failing regression for a defect or a concrete before-example for an enhancement.
Run focused tests while editing and `./scripts/verify.sh fast` before submitting a candidate.
When a Domain Core record changes, regenerate and stage its generated schema with that same change using the Check Plan.
Use the additional checks in [Check Plan](../CHECK_PLAN.md) that exercise the changed behavior.
For local Python checks, give the checkout its own editable environment and synchronize it with `uv sync --frozen`.
Record the tested commit or working-tree diff, the `uv.lock` digest, and the actual tool versions in the check evidence.
For a final exact multi-shard candidate, check `./scripts/verify.sh revision <full SHA>` before and after the gate.
Confirm and record that affected imports resolve inside that checkout using the modules' `__file__` paths.
When a binding differs, correct the environment and rerun the affected check before using the result.
Keep the tested checkout frozen during a running binding-sensitive check; continue edits in another checkout.
If the checkout changes under the check, invalidate that mixed result and rerun only the affected selection.
Commit and push the candidate, then request review with the behavior change, checks, and any remaining question.
Review the requested commit through Git; a shared checkout need not move for a read-only review.
Send one consolidated revision request when changes are needed.
Continue on the same PR and rerun checks affected by the correction.

Full PR CI supplies the full-suite merge gate.
A reviewer uses existing results and runs additional probes only to resolve a concrete concern.
Do not repeat full verification solely to produce an independent receipt.

## Long checks and CI

The agent follows [Long-Running Operations](long-running-operations.md) through completion without a second instruction.
Use GitHub Actions or an authenticated GitHub client to find the `pull_request` CI run for the current PR head.
Limit the wait to 30 minutes per run, for example with a bounded `gh run watch <run-id> --repo <owner/name> --exit-status`.
Use the GitHub integration if the local CLI lacks access.

Inspect failed jobs and logs, fix defects on the same branch and verify the new head.
Retry only failed jobs for a confirmed transient failure within budget.
Treat missing, cancelled, stale or unfinished required checks as unverified.
Before recommending merge, recheck the PR head, target base and current protection rules; require successful current CI, including `verify`, for the intended combination.
Record the local head, tested checkout/merge tree and base beside the run link. If only the base moves, even same-head green CI or a rerun of the old event leaves the intended combination unverified until it is tested.
Record the actual adopted commit separately.

## UAT and completion

After code approval and successful required checks, mark the PR ready for review.
Prepare the smallest user acceptance test (UAT) that exercises the promised outcome.
Give the operator the starting state, action, expected observable result and evidence to inspect.
Automate setup, replay and comparison wherever the protocol permits.
Leave the experience and acceptance decision to the operator.
For a policy change, use a concrete decision scenario.
State what the evidence establishes and what remains unverified against the promised outcome.
Preparation for that outcome is not completion; a documented prerequisite suffices only when the package promises that decision scope.
Do not add future features or unrelated verification obligations to close the current slice.
The operator's UAT acceptance and merge close the work.
No separate completion ledger is required.
