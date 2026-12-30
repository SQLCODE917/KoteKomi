# Cloud workflow

Ferro supervises one Cloud worker at a time.
Ferro records the operator's authorization and assigns the branch.
The worker owns code writes on that branch.
Git establishes what survived a restart.
Continuous integration (CI) verifies a specific revision.

Use [Implementing a TDD](implement-tdd-workflow.md) for development and review.
Use [Long-Running Operations](long-running-operations.md) for deadlines, access and retries.

## Execution plan

Keep a short plan with the work:

- Goal and constraints — observable result, preserved behavior and exclusions.
- Approved envelope — repository, branch, worker, workspace, permitted writes and operations.
  Pin applicable Source identities, permitted model and runtime versions, and destinations.
  Declare cumulative spend, call and time limits, per-run protective caps and stop conditions.
  Record the operator's approval at assignment. Preserve tool, system and explicit human approval gates.
- Last evidence — exact SHA/tree, recoverable Git ref, worker status, run identifiers, commands,
  outcomes, local verification scope/status and current hosted check links kept distinct.
- Next action — outcome-dependent eligibility, checks, owner and restart command from the operator entry point.
  Name the independent assessor when required, who dispatches it, and the next observation time.

The envelope authorizes only its stated work; silence grants no permission.
The worker proceeds with the next eligible slice inside that envelope without a second supervisory approval.
Work outside the envelope or a materially different outcome requires a scope decision.

## Start or recover

1. At assignment, Ferro arranges a bounded status check or completion notification.
   On recovery, check the original Cloud task by ID for terminal status and outstanding operations.
   Use the next observation time to detect a stale pending handoff.
   Resume the recorded decision or dispatch its named assessor; silence and unknown status leave ownership unchanged.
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
   At each terminal checkpoint, the worker records the verified results and remaining limits.
   Dispatch the declared independent assessment at completion through the assigned owner, without a new operator instruction.
   Verify that the named assessor actually starts against the sealed revision; an idle recipient is not a running assessment.
   Give a fresh worker the exact commit and the operator command to trace independently before relying on a previous summary;
   reuse existing evidence and probe only a concrete unresolved boundary.
   Resume that assessment if delivery is stale, rather than repeating the completed operation.
   Apply the recorded eligibility and stop criteria before starting dependent work.
   Continue independent authorized work while a required assessment or decision is pending.
   Escalate a material scope change, unresolved ambiguity, exhausted limit or missing authority.
   Also escalate a failure that risks unsupported output or irreversible change.
   Correct a proven reversible check or zero-send preflight failure under [Long-Running Operations](long-running-operations.md#start-wait-and-recover).
   Keep competing writes blocked.
4. Before launching multi-shard local verification, choose the coherent batch's final revision and check selection.
   Guard the exact checkpoint using the [local verification workflow](implement-tdd-workflow.md#implement-and-verify).
   Make one atomic local commit per independently verified slice and run its focused checks.
   Use fast and applicable production-boundary proof for intermediate candidates.
   Run full local shards only when the task's independent or offline verification requires them.
   When grouping is permitted, push locally verified commits together; the final exact head must pass
   the [full PR merge gate](implement-tdd-workflow.md#long-checks-and-ci).
   If the final candidate fails, preserve earlier independently verified slices and identify their outstanding checks.
   Do not interrupt meaningful checks or bypass a cancellation refusal.
   Check the branch and remote base again after local verification.
   Use normal pushes to the assigned branch only.
   Before releasing custody, confirm the remote checkpoint SHA and record its checks and next action.
   Identify intermediate SHAs that did not run hosted CI.
   Continue the same assigned branch rather than accumulating parallel candidates.
   Retire obsolete branches only after verified adoption, recoverable Git history and the operator's authorization.

At a handoff, Ferro tells the operator who acts next and what will trigger the next update.
Say explicitly when the operator need not act.
Keep routine progress in the task or Activity rather than sending duplicate status messages.

Use these handoff decisions to check the rules:

- A pinned preflight passes while Ferro is unavailable.
  With the launch already inside an approved envelope, start after the successful preflight.
  A Source outside the envelope, exceeded cap or missing approval means hold the launch.
- A sealed ordinary run awaits independent whole-Document assessment.
  Dispatch the assessor at completion and schedule a check for the result.
  A passing assessment triggers the eligible next probe within the approved caps without another supervisor instruction.
  An absent, ambiguous or failing assessment blocks that probe, not independent safe work.

## Publication and acceptance

A failed required check leaves the branch unverified and blocks merge.
Diagnose, fix or revert the regression within scope and the declared iteration limits.
Do not publish a candidate with a known required local failure except an authorized corrective commit for rechecking on that branch.
Never rewrite history.
While the gate remains closed, preserve verified work and continue authorized independent checks.
Stop or rescope unfinished work only for exhausted limits, missing authority or a real conflict.

Exercise the gate locally with `./scripts/verify.sh aggregate fast=success shard=failure browser=success`.
Expect exit 1 and keep merge blocked.
This simulation leaves shared checks untouched.
Use [current PR evidence](implement-tdd-workflow.md#long-checks-and-ci) before recommending merge.
Missing, stale, failed or interrupted CI leaves verification open.
If the operator accepts equivalent local evidence, record which exact revision, required checks and pinned
environment passed. It does not create a hosted result or authorize bypassing protected checks.
Give the operator a reproducible user acceptance test (UAT).
For disputed extraction, show the original passage and observed result.
The operator decides meaning, UAT acceptance and merge.

## Closeout

Use the [retrospective in the existing handoff](long-running-operations.md#retrospective).
When evaluating grouped pushes, compare push count, hosted jobs or runner time, and the delay from local verification to a recoverable remote checkpoint.
Preserve authorization, provenance and release gates.
