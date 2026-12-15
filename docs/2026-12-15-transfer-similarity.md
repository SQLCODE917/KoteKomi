# Preserve explicit transfers during Event selection

## Decision

“Maya mailed Felix flowers” can disappear before review.
The verb judgment says the action occurred in the sentence, but the similarity judgment says the verb only compares two things.
A prompt change can reverse both errors and correct rejections.
Keep both judgments and resolve the conflict with the [existing recipient grammar](2026-12-15-recipient-roles.md).

## Contract

For a verb classified E and then Y for standing similarity, retain the exact verb for review only when the same sentence satisfies the full recipient construction and no linked noun has already been selected.
Require the named subject, supported action, object and single named recipient in their exact source positions.
Use the same analysis as the original trigger selection.
A preposition, a name or a verb alone cannot establish the construction.
Keep the original model replies and record the reason for the decision in the reconciliation trace.
Pin that rule in the ingestion policy so a previously suppressed result cannot stand in for a fresh extraction.

Preserve standing relations such as “Maya resembled Felix” and the existing treatment of incomplete or malformed answers.
A selected verb still needs normal identity and evidence review.
The operator confirms the roles before recomposition can propose the Assertion on the pending Event.
Delivery and acceptance require separate evidence.

## Verification and stopping point

Compare both revisions with the same captured judgments, specialist outputs, names and review decisions.
Require two additional complete pending Assertions among six affirmative cases, preserve every earlier success and add no unsupported Assertion among six controls.
Check exact statement evidence, participant identities and repeatable review.
Keep unselected Events in the denominator.
Run one separate check on eight unfamiliar clauses after implementation freezes.
Keep the operator's UAT decision separate from the technical probes.
Stop after this correction and report any remaining losses.

## Follow-up

[Resolve conflicting judgments on transitive verbs](2026-12-15-standing-similarity.md) extends the conflict rule beyond recipient constructions while retaining their original decision.
