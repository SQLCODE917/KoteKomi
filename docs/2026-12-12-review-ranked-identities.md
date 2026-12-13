# Review ranked identity suggestions for an Event

**Target not met.**
The [paired outcomes and decision](2026-12-12-extraction-improvements-agile-package.md#decision-after-the-blinded-review) close this experiment.
[Exact occurrence selection and reuse](2026-12-13-exact-occurrence-reuse.md) shipped separately.
The design below records the original proposal and baseline behavior.

## Original proposal

The operator must see competing external identities and select the intended occurrence before recording a local identity.

## Current path and first change

[HP-3](../packages/application/src/kotekomi_application/hybrid_entity_grounding.py) retains ranked external candidates, scores, titles and NIL entries for eligible mentions.
Eligibility addresses mention boundaries and references.
It cannot decide between external identities.
[Candidate construction](../packages/application/src/kotekomi_application/identity_occurrence_acceptance.py) takes the first entry and sets `ambiguous=False`.
In a synthetic function check, both 0.50 versus 0.50 and 0.99 versus 0.01 gave the same unambiguous result.
The [packet builder](../packages/pipelines/src/kotekomi_pipelines/event_review_workflow.py) discards the other ranks and substitutes Source text for missing labels.
The [CLI](../packages/pipelines/src/kotekomi_pipelines/cli.py) selects the first occurrence matching the supplied text.
The [decision use case](../packages/application/src/kotekomi_application/event_construction_review.py) constructs an unambiguous external candidate after the operator supplies a local identity.

Start with a failing packet and decision regression for the repeated Anthropic occurrences in paragraph 0011.
Preserve each occurrence's ranked evidence and require an explicit occurrence choice for repeated text.
Leave the specialist models and external knowledge base unchanged.

## Binding outcomes

- The Application Layer keeps the exact occurrence, eligibility and ordered alternatives together.
  Include rank, external ID or NIL, score, title and label where present.
  Keep an empty list distinct from an explicit NIL result.
  A missing label cannot hide the title or substitute a verified identity.
- The packet distinguishes a suggestion, unresolved competition, a proposed external non-match and missing evidence.
  These are proposed review dispositions.
  Show the reason and preserve original scores without presenting them as probabilities of truth.
  A tied pair of distinct external IDs stays unresolved.
  A high score alone cannot resolve an identity.
  Begin conservatively by showing alternatives without recommending a winner unless independent context distinguishes one.
  Use existing class evidence only for the identity it describes.
  Never encode fixture names or IDs in production rules.
- The Pipeline presents these distinctions in the existing packet.
  Leave unique text selection usable.
  With repeated text, require a packet occurrence selector such as the displayed starting offset.
  Reject a missing or inconsistent selection before any write.
  Revalidate run, Event, Source binding and span from the current packet.
- The operator can explicitly identify an eligible occurrence as a new local Actor or Organization or select an existing one.
  An external NIL or tie cannot silently authorize a local identity.
  Preserve explicit manual identification even with a NIL result.
  Keep the human decision distinct from the external match throughout proposal validation.
  Preserve the rejection of unresolved automatic proposals.
- Keep the existing transaction for identity acceptance, evidence and construction review.
  Preserve idempotent retry, conflict rejection, rollback and recorded reviewer.
  Recomposition writes a separate pending Assertion ProposedChange.
  Saved replay must show the reviewed identity and original evidence.
  Approval of that Assertion remains separate.
  Derive the packet from the Archive without rewriting earlier captures.

This changes candidate presentation and duplicate-text selection in the [operator workflow](operator-ingestion.md).
Update that guide and the [check plan](CHECK_PLAN.md) with the implementing change.
No new canonical record or external lookup is proposed.

## Bounded decision and human check

Use the [package comparison](2026-12-12-extraction-improvements-agile-package.md) within its first-cycle limits.
Start with the captured policy, criticism, integration and announcement statements as regression controls.
Use the same three development paragraphs for the diagnostic.
Before comparison, freeze up to 16 additional source-order statements containing repeated names, competing entries or NIL.
Include all qualifying statements up to the cap and report the actual count.
If no decisions can differ, stop.
A perfect reordering cannot recover an absent candidate.
Test whether the operator can avoid a wrong external match and still identify the local participant.

For each version, have the operator open the packet and choose or defer an identity without seeing the answer key.
Record wrong first choices, explicit deferrals and correct choices per distinct decision opportunity.
Compare wrong choices at equal or higher correct coverage.
For recommended identities report errors divided by recommendations and recommendations divided by opportunities.
Zero recommendations leave the error rate undefined.
Pair repeated mentions by span and report correlated errors together.
Use the same approved classifications and predicate in both versions.
Inspect the resulting proposal and saved replay against the frozen meaning.

Adopt on the package outcome.
Retain the narrower review change through explicit review if it prevents at least one wrong human choice, preserves correct choices and loses no complete Assertion.
A richer display alone earns no capability credit.
If the human comparison cannot run, report packet verification only and apply the package stop rule.

Keep the existing [captured journeys](../packages/pipelines/tests/test_ipi_production_promotion.py) and [announcement](../packages/pipelines/tests/test_announcement_review.py) green.
Exercise tied and weak matches, an empty ranking, NIL, a missing label and a repeated name with different contexts.
Verify duplicate selection, stale evidence, retry and rollback through the real [review commands](../packages/pipelines/tests/test_operator_journey.py).
A human checks both the intended occurrence and the resulting pending Assertion in saved replay.
