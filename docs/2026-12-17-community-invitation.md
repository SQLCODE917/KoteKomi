# Preserve the Community Invitation

- Status: Implementing; human UAT remains required
- Tracker: [Whole-Document intelligence coverage](https://github.com/SQLCODE917/KoteKomi/issues/47)
- Fixed source item: 17

## Operator Outcome

The operator can review the fixed Source's complete invitation without treating the invited activities as completed actions.

The Source says:

> HealthyJoCo invites all community members to explore the CHIP and discover ways to get involved in shaping a healthier Johnson County.

KoteKomi must offer `HealthyJoCo` as the exact subject, `invites` as the relation, and the complete audience-plus-content phrase as the object.

The nested `explore`, `discover`, `get`, and `shaping` Events remain held.

The Pipeline must create only a pending Assertion proposal after the existing identity review.

## Current Valid Behavior and New Failure

The current Pipeline retains the `invites` Event.

Its review packet offers `HealthyJoCo` as the subject and `all community members` as the object.

The exact-argument interpreter already carries one typed grammatical decision through Candidate inventory, source-grounded selection, review, and composition.

Those behaviors remain valid.

The current packet splits the invitation content into four nested Events.

That loses what community members are invited to do and can misread the nested activities as independent actions.

## Source-to-Output Trace Before Editing

Production ownership before this slice is:

1. `hybrid_event_triggers.py` and `hybrid_event_semantics.py` retain the source-grounded `invites` Event and its nested Events.
2. `parser_constituent_candidate_generation.py` builds the Candidate inventory and calls `interpret_exact_arguments`.
3. `source_grounded_selection.py` consumes a stored exact-argument decision when one exists.
4. `event_review_workflow.py` renders the subject, relation, object, evidence, and identity choice.
5. `decontextualization_composition.py` consumes the same decision and creates the proposed Assertion.
6. `hybrid_document_orchestration.py` reconciles paragraph coverage, decides the AnalysisRun scope and origin, publishes reconciliation outputs, and closes the IngestionRun in one mixed function.

The functional behavior belongs in `exact_argument_interpretation.py`, a focused Application Layer regression, and the real review-and-recomposition Pipeline test.

The closure refactor belongs in `hybrid_document_orchestration.py` and its existing coverage and ingestion regressions.

## Bounded Grammar Contract

The invitation rule requires the fixed dependency shape from the repository-pinned Stanza specialist:

- `invites` is the sentence root and has one nominal subject;
- it has one direct audience object and one `to`-marked open complement;
- the audience starts before the complement and the combined content is contiguous;
- every token inside the combined object has an allowlisted dependency relation; and
- the relation lemma is `invite`.

The rule stores the complete source-exact audience and invitation content as one object.

A different governing verb does not enter this route.

Nested activity Events do not reuse the whole invitation.

## Paired Closure Refactor

This slice uses the unchecked source-coverage and closure seam in the durable refactoring queue.

`HybridDocumentClosurePlan` will own the deterministic decision that maps validated coverage into an AnalysisRun, planned items, and executed-or-reused origin.

`close_hybrid_document_ingestion` will remain the effect shell for Ledger and Archive writes, reconciliation publication, proposal submission, and atomic IngestionRun closure.

The next source-coverage change will edit the plan owner instead of mixing policy into the effect shell.

The separate “Give source coverage one owner” checklist item remains open.

Item 17 already reaches paragraph analysis, so this slice does not pretend to recover a skipped heading or contact block.

## Places That Can Disagree

The invitation's exact roles have one authoritative owner before and after this slice: `interpret_exact_arguments`, **1 → 1**.

Selection, review, and composition consume the stored decision.

Downstream semantic re-derivations remain **0 → 0**.

The AnalysisRun state, planned-item scope, and executed-or-reused origin currently have one implementation inside the effectful closure function.

The refactor keeps **1 → 1** decision ownership while moving that policy into the typed closure plan.

No downstream site re-derives it.

Independent source, receipt, digest, accepted-state, transaction, and write-authorization checks remain.

## Evidence and Limits

The focused Application Layer regression must prove the complete invitation, a changed-governing-verb near miss, and no duplicate complete statement on nested Events.

The Pipeline regression must prove the existing identity review feeds one pending Assertion proposal with exact statement evidence.

The closure regressions must preserve complete, gap, reused, conflicting, and empty coverage behavior.

This slice makes no OpenAI call.

The pinned Stanza parse uses the approved public sentence only.

Offline source-exact tests do not establish a fresh whole-Document result.

Item 18, plan-link availability, remains separate.

Human UAT decides support, adoption, and merge.
