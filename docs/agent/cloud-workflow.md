# Cloud workflow

Ferro supervises one Cloud worker at a time.
Ferro assigns the branch and confirms the budget.
The worker owns all writes on that branch.
Git establishes what survived a restart.
Continuous integration (CI) verifies a specific revision.

Use [Implementing a TDD](implement-tdd-workflow.md) for development and review.
Use [Long-Running Operations](long-running-operations.md) for deadlines, access and retries.

## Execution plan

Keep a short plan with the work:

- Goal and constraints — observable result, preserved behavior and exclusions.
- Ownership and limits — repository, branch, worker, permitted writes, time, spending and approval gates.
- Last evidence — expected full SHA, worker status, commands, outcomes and CI run link with tested SHA.
- Next action — first safe step, files, restart command, checks and success measures.

## Start or recover

1. Ferro checks the original Cloud task by ID for terminal status and outstanding operations.
   Silence, stale updates and unknown status leave ownership unchanged.
   Confirm termination and reconcile outstanding writes before assigning another worker.
2. Compare the assigned SHA with Git and the worker's last report.
   Run these commands from the checkout with the assigned branch in `branch`.
   For a push run, filter the results by branch and confirm the event and SHA.

   ```bash
   git status --short --branch
   git rev-parse HEAD
   git ls-remote origin "refs/heads/$branch"
   gh run list --workflow ci.yml --branch "$branch" --commit "$(git rev-parse HEAD)" --json headSha,event,status,conclusion,url
   ```

3. Inspect any unexpected commit and recover the original operation's result before repeating it.
   While waiting, continue disjoint safe work such as reading fixtures or testing an isolated copy.
   Keep competing writes blocked.
4. Check the branch and remote base again after local verification.
   Make one atomic local commit per verified slice.
   When the task and repository policies allow grouping, push locally verified commits together.
   Use normal pushes to the assigned branch only.
   Before releasing custody, confirm the remote checkpoint SHA and record its checks and next action.
   Identify intermediate SHAs that did not run hosted CI.

At a handoff, Ferro tells the operator who acts next and what will trigger the next update.
Say explicitly when the operator need not act.
Keep routine progress in the task or Activity rather than sending duplicate status messages.

## Publication and acceptance

A failed required check blocks publication and merge.
Allow tested offline work and one bounded in-scope attempt to diagnose and fix or revert the regression.
Publish only an authorized corrective commit for rechecking on that branch.
Never rewrite history.
If the attempt fails, keep the gate closed and use remaining time for independent evidence.
Stop or rescope unfinished work only for exhausted limits, missing authority or a real conflict.

Exercise the gate locally with `./scripts/verify.sh aggregate fast=success shard=failure`.
Expect exit 1 and withhold publication.
This simulation leaves shared checks untouched.
Use [current PR evidence](implement-tdd-workflow.md#long-checks-and-ci) before recommending merge.
Missing or stale CI leaves verification open.
Give the operator a reproducible user acceptance test (UAT).
For disputed extraction, show the original passage and observed result.
The operator decides meaning, UAT acceptance and merge.

## Closeout

Use the existing handoff to compare one consequential decision with the evidence available at the time.
When evaluating grouped pushes, compare push count, hosted jobs or runner time, and the delay from local verification to a recoverable remote checkpoint.
If the task taught nothing reusable, close it without changing guidance.
Treat a justified departure from the suggested sequence as evidence, not a failure.
Preserve authorization, provenance and release gates.

Fix the underlying tool, code or fixture when that addresses the cause.
Keep a one-off lesson with the task.
Update shared guidance only for a likely recurrence or a serious failure worth preventing.
Replace the smallest existing instruction that needs to change.
Name the situation, the better default, when to depart from it and a check that could disprove the improvement.
Do not require a separate retrospective form or approval step.

This guide preserves the current instructions from the
[pinned source revision](https://github.com/SQLCODE917/KoteKomi/blob/160735011ba3a1dd07ffc2e1828969a15d5520e9/docs/agent/cloud-workflow.md)
without restoring its superseded trial note or unrelated code.
