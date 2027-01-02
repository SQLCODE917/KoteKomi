# Pipeline Improvement

## Purpose and Scope

Build a working intelligence Pipeline through bounded production improvements.
Measurement selects and verifies that work.
Additional reports, experiments, and tests do not substitute for usable intelligence.

Apply this policy to capability work, Pipeline changes, experiments, and Agile packages.
Use the existing package tracker or task record for decisions and evidence.
This policy requires no new service, dashboard, registry, or evaluation framework.
It governs agent work; the master design and accepted contracts continue to govern Domain meaning.
Preserve existing package targets and declared approval gates.
Apply these rules to new work and remaining decisions without rewriting historical evidence.

An Assertion states one atomic meaning with its participants, relation, qualifiers, classifications, and evidence.
Assess completeness against a reviewed source meaning, including essential complements, polarity, modality, attribution, and time or place.
An inspectable proposed Assertion remains distinct from accepted Ledger intelligence.
Evidence that a Source asserts a statement does not establish that the statement is independently true.

## Plan an Agile Package

Trace the operator journey using [Understand and adapt](implement-tdd-workflow.md#understand-and-adapt).
Separate observed behavior from suspected causes; record only findings that change a decision or expose a consequential unknown.
Select the smallest useful end-to-end increment, including the caller changes needed to keep it working.
Keep only the active TDD detailed; later increments remain tentative outcomes until implementation evidence informs the next choice.
Use [Writing TDDs](writing-tdds.md) to distinguish binding contracts from proposals and sufficient evidence from repeated checks.
Challenge a cross-boundary assumption with a focused probe or reviewer when it remains consequential and unresolved.
A separate planning review is not a prerequisite for every cross-boundary change.
After delivery, revise the existing package's current direction and resolve changed product decisions with the operator before detailing the next slice.
A completed subtask does not establish the complete operator result.
Keep this reasoning in the package and TDD; no additional plan, approval sequence, or evidence inventory is required.

## Choose and Deliver Work

1. Name the operator action, current failure, and required visible result.
   Start from the actual command and retained Source or saved state before choosing the implementation.
   For semantic work, identify a source statement and its complete expected meaning, one adverse case,
   and the ordinary review/readback that would prove the outcome.
   For maintenance, name the failure or cost and the product path it affects.
2. Locate the first blocking stage using existing typed observability and retained records.
   Record a suspected cause as a hypothesis until a focused check establishes it.
3. Compare feasible corrections across stages before selecting an approach.
   Consider affected statements, expected user benefit, effort, risk, dependencies, and confidence in the evidence.
   Compare alternatives outside the last edited component when the observed failures provide them.
   Explain the selection briefly; do not invent precise benefit estimates or alternatives without evidence.
   For model-dependent corrections, use [Task design and verification](model-runtime.md#task-design-and-verification).
4. Implement the smallest independently shippable correction that advances the intended operator workflow.
   Name its affected cases, expected production behavior, and stop condition before starting.
   Write a focused TDD when a boundary changes.
   Use the retained production entry points and existing review requirements.
5. Verify the implementation and assess the complete result separately.
   Trace source content through evidence, the proposed record, persistence, and presentation where those boundaries apply.
   For a promised graph connection, check the same statement and its evidence from each independently
   evidenced participant. A readable literal object is not an independently traversable entity.
   Keep failures visible by source statement or Event.
   Apply the [retention decision](#completion-and-retention) at the owning boundary before choosing the next correction.
6. Reassess priorities after each production cycle.
   Continue in the same stage only when current evidence ranks it above feasible alternatives elsewhere.
   Code already written and an almost-passing case are not evidence of user benefit.

The first blocking stage is an investigation starting point, not an automatic priority or a proven cause.
For example, absent selected roles do not alone establish a grounding defect.
A large loss count does not establish that a proposed correction will recover those losses.
Choose the smallest useful path to the operator result rather than maximizing an intermediate score.

## Evidence and Claims

State observations, hypotheses, and demonstrated causes separately.
Name the tested revision, inputs, assessed population, and limitations beside a result.

| Evidence | Permitted conclusion |
| --- | --- |
| Engineering tests pass | The tested contracts hold |
| Exact Source context or a typed hold verified | The tested stage preserves the declared Source binding or reports the blocker |
| Scripted model response replayed | The tested production boundary behaves as observed for that fixture |
| Event discovered | The Pipeline identified a possible happening |
| Proposition composed | Current structural rules accepted that proposition |
| Complete meaning and evidence assessed | That particular result satisfies the declared semantic rubric |
| Development cases improve | The change helps those assessed development cases |
| Reserved cases improve | The comparison provides transfer evidence within that assessed set |
| Human effort measured under a fixed protocol | That protocol permits an operator-effort comparison |

Credit semantic progress when the production path yields a result with assessed meaning, essential qualifiers, and Source evidence.
Label scripted responses and counterfactual counts as fixture or diagnostic evidence.
Distinct live runs can differ in model outputs and machine load.
Equal model-call counts do not prove equal outputs or explain a timing difference.
Replay exact recorded outputs at their owning Source and policy boundary in disposable state without new generation; require the same fault to fail before and pass after the fix before any necessary fresh bounded ordinary run, and label the replay as fixture evidence.
Finite case evidence does not establish general extraction reliability.

## Verification and Measurement Scale

Choose evidence that can reliably distinguish the promised result from a plausible incorrect result.
Use the narrowest sufficient boundary; cost alone does not justify weaker proof.
Reuse captured Source inputs and parses for deterministic selection and composition changes.
Verify the exact Source context, policy version and receipt digests through the production boundary validators.
For a review-dependent result, verify the saved decision and the exact evidence it authorizes.
Run fresh ingestion when the changed boundary or acceptance claim requires fresh execution.
Do not repeat a full ingestion solely to regenerate unchanged intermediate inputs.
Follow [Long-Running Operations](long-running-operations.md) for authorized live runs and expensive checks.

A bounded bug fix needs a failing regression and verification through its affected product boundary.
A behavior-preserving refactor needs characterization tests and the same behavior after the change.
Neither automatically needs a new corpus, timed study, or reserved partition.
A claim of lower operator effort requires measured effort under a declared protocol.
A claim of transfer requires cases unavailable to implementation decisions.
Declare broader capability targets, denominators, and assessment rules before implementation or measurement as the package requires.

Use existing Ledger and Archive records before adding instrumentation.
Keep a manual timing or assessment table when it suffices.
A missing metric warrants only the smallest addition needed for the declared decision.
The package states a setup budget before instrumentation starts.
Reaching that budget requires a decision about the missing evidence, not an automatic instrumentation increment.

## Iteration Limits and Autonomy

A production cycle tests one user-visible improvement hypothesis through implementation and assessment.
It is not an individual edit, test run, or debugging step.
Capability packages default to at most two production cycles unless their approved scope specifies another limit.
Each cycle permits one bounded diagnostic experiment, one implementation approach, and one corrective attempt against its target cases.
These limits govern capability experiments, not the number of edits or review revisions needed to satisfy a selected contract.
Ordinary debugging and contract-preserving adaptation follow [Implementing a TDD](implement-tdd-workflow.md#understand-and-adapt).
Focused regression and cause-isolation checks are verification, not separate production experiments.
Repeated probes that seek a new improvement hypothesis consume the diagnostic budget regardless of their label.
Renaming an experiment, repairing tests, or refining a report does not reset a consumed cycle.

Before an experiment, name the implementation decision each possible result will change.
Specify the next implementation action for an inconclusive result.
If every result leads only to more investigation, revise or omit the experiment.
When a bounded attempt leaves the promised outcome held or unchanged, record the first unresolved boundary.
Close that attempt and compare feasible corrections across stages again.
Resolve a safety defect or revert its change even when the cycle budget is exhausted.
Do not start another cycle after the package limit without an explicit scope decision.

Continue routine implementation, fixture authoring, wiring, and verification within the authorized scope.
Module count, missing test fixtures, and an ordinary failed attempt are implementation work, not approval blockers.
Preserve reviewable work and continue independent authorized tasks while a human decision is pending.
Human gates declared by the package must precede the work they govern.
An autonomy instruction does not authorize bypassing those gates or approving meanings on the human's behalf.
Escalate a concrete unavailable capability, an unapproved semantic extension, or a decision outside accepted scope.
Present the evidence and the smallest concrete decision needed.

## Whole-Document assessment

Start with a complete Source selected before inspecting extraction quality.
Record its identity and version. Inventory every page and content unit in reading order.
Include headings, tables, captions, lists, footnotes, repeated text and unreadable regions.
Reconcile the inventory with the original Source before using extracted text as a denominator.
Record failed, skipped, held, duplicate and non-informative units with reasons and count them explicitly.
A failed parse or an unprocessed page remains a gap even when every extracted paragraph succeeds.

| Measure per Document | Count |
|---|---|
| Analysis coverage | Units actually examined by the Pipeline divided by all source units. Aim for 100%. |
| Intelligence yield | Units supporting at least one correct, useful item divided by all units. Also show the fraction for informative units. Aim for most content. |
| Completeness | Distinct complete supported items recovered divided by all expected items in the independent reading. |
| Fidelity | Count unsupported, incomplete, duplicate and uncertain outputs separately. Check roles, scope, dates, polarity and modality. |
| Graph access | Expected participant and statement pairs reachable with matching evidence divided by all expected pairs. Also report retrieval conditional on acceptance. |

Keep raw counts alongside ratios. Mark unknown denominators unmeasured and empty denominators inapplicable.
Count each unit once for yield. One unit may support multiple items and one item may span several units.
Keep meaningful standing relations in scope even when a clause describes no Event.
Report proposed, accepted and retrievable results separately. Distinguish automated extraction from assisted review.
Never fill gaps by inventing a claim. Compare versions on the same inventory and retain failures.
Use the first loss for each missed item to prioritize the next improvement across stages.
Report review effort separately when measured.

For UAT show the complete Source alongside supported items, connected participants, exact evidence, omissions and uncertain readings.
Expose unexpected additions and duplicates. Describe any substitutions in the run.
Ask for a judgment on the resulting intelligence. Prepare lower-level diagnostics independently.
A mechanism test establishes a boundary, not whole-Document performance.
Credit a targeted actual probe only for an independently assessed novel Source meaning.
Repeated support or additional proposal rows are not yield.
Update the whole-Document score on its declared denominator only after fresh ordinary full-Source execution and assessment.
Report additional independently assessed meanings outside the frozen cohort separately.

## Assessment Integrity

The agent reads the complete Source independently of the local model's answers.
Record expected meanings, evidence spans, uncertainty and permissible alternatives before examining predictions.
Use these agent assessments to develop, compare, fix and verify without per-clause human decisions.
Label the assessor, capture order and prior exposure. Mark retrospective comparisons as such.
Preserve existing operator decisions and any explicit blind protocol. Record disputes without rewriting history.
Defer ambiguous cases and continue independent work. Escalate product decisions when necessary.
The operator judges the Source and resulting intelligence together at UAT, decides adoption and merges.
Development assessments never grant authority to accept production ProposedChanges.
Fix in-scope statements, admissible omissions, denominators, and targets before the comparison they govern.
Retain missed Events, unsupported statements, and unfinished attempts in the declared population.
Account for unsuccessful effort and waiting under the approved protocol.
Unknown effort is unmeasured, not zero.

Record who performed each assessment and which tasks an agent assisted or performed.
Agent execution time cannot replace human active-review time.
Disclose changes in reviewer, protocol, population, or implementation order before interpreting the result.
Preserve completed measurements and their provenance when a human delegates later work.
Do not combine incompatible measurements into an acceptance claim.

For consequential semantic or transfer changes, an independent evaluator selects complete unseen Source documents, prepares a source-grounded assessment inventory and acceptance criteria before the candidate is frozen, and keeps the reserved content and expected meanings outside the implementing agent's context.
Developer fixtures and counterfactual controls demonstrate the intended mechanism; independently assessed ordinary execution on the reserved documents tests product transfer. Include source-disjoint positive, adverse, ambiguous, and otherwise comparable changed-fact cases where relevant.
Freeze the candidate revision and evaluation criteria before the independent run. Assess precision and coverage at the exact evidence and complete-meaning boundary; account for valid unanticipated discoveries separately, not as false outputs merely because they were absent from the expected inventory.
No fixture input substitution, recorded model response, or assisted review can stand in for an ordinary automatic extraction claim. Use them as separately labeled proof of their actual boundary.
After exposure or evaluation, those cases can inform development but cannot remain fresh independent evidence.
Do not tune against reserved failures and claim the same evaluation as independent validation.
Reviewed expected meanings are not regenerated from changed implementation output.
Scale independent evaluation to the risk and breadth of the claimed change; do not require a fresh corpus or full gate for each focused correction.
Join construction reviews to their Assertion proposals rather than counting unrelated ingestion proposals as reviewed results.
Assessment of a proposed Assertion does not accept it into the Ledger.

## Completion and Retention

Report these three decisions separately.

| Decision | Required evidence |
| --- | --- |
| Implementation verified | Applicable tests, formatting, lint, typecheck, and contract checks pass |
| Capability demonstrated | The changed boundary provides the declared behavior on named cases; assess meaning and evidence for semantic claims |
| Package target met | The declared package acceptance gates pass on the declared population |

Engineering completion alone does not complete a capability package.
Maintenance work can finish against its declared engineering and operational requirements without claiming extraction gains.
Use the existing tracker to distinguish implementation progress from the package result.
When the allowed evaluation ends below target, close it as `Target not met`.
Keep the declared package target and request a scope decision before starting another experiment outside the approved scope.

Retain an independently demonstrated improvement through normal review when it advances the complete operator workflow, even below the package target.
Verify its owning boundary and preserve existing supported behavior, required invariants, and declared approval gates.
An unrelated unresolved failure does not block retention.
Do not claim semantic gains from text fidelity, structural acceptance, or engineering checks alone.
Block or correct a change that introduces a supported-behavior regression, violates a trust invariant, or fails required checks.
Revert work that provides no verified benefit or cannot satisfy these conditions.

Record the demonstrated guarantee, its owner, tested scope and evidence in the existing tracker.
Use that guarantee to narrow the next diagnosis to the first remaining unverified or failing boundary on the affected path.
Reopen an established guarantee only when new evidence contradicts it or a change affects its assumptions.
Do not extend a guarantee beyond the assessed cases or infer that an untested stage works.
Compare remaining addressable failures across the Pipeline and select the most valuable bounded correction.
State why it outranks alternatives and what remains unknown.

For a failure after some Pipeline work can already be saved, use a mixed-state acceptance fixture up front: one result already saved, later work failed or absent, and a unit with no work to do. Check the reported outcome and what remains inspectable. Extend a fixture, not the number of process gates.
