# Find one supported Assertion from each participant

## Decision

Start [issue 47](https://github.com/SQLCODE917/KoteKomi/issues/47) with a bounded retrieval correction.
On 3a88bf7 the 19 successful #46 replays yielded 15 of 34 graph lookups after scripted approval.
All eleven recipients and eight joint subjects were unreachable.
This measures access conditional on approval. It leaves whole-Document quality unmeasured.

## Contract

Keep the current Assertion filter and the existing traversal in both directions.
Interpret named roles from accepted Assertions and check the matching Event participant lists by identity and kind.
Use one subject link per joint member and one recipient link for a reviewed recipient.
Keep the object, direction, exact evidence and shared action intact.
An intended recipient does not establish delivery.
Create no reciprocal Assertion, inferred Relationship or second Event.
A joint Assertion may precede Event approval. Defer its participant links until that Event is accepted.
Reject malformed or inconsistent role bindings.
Replace stale projections even if the Ledger content has not changed.

## Verification and limits

Use one implementation and at most one corrective cycle.
Require 15 retained plus 19 recovered lookups, one supported result each on the isolated cases.
Exercise distinct Sources, a repeated Organization, a namesake, an unaccepted Event, supersession and retraction.
Keep the original model replies and review decisions fixed. Report substitutions.
Show a complete Source beside the resulting intelligence for UAT under [whole-Document assessment](agent/pipeline-improvement.md#whole-document-assessment).
Keep Briefing rendering and grammatical analysis separate from graph retrieval.
