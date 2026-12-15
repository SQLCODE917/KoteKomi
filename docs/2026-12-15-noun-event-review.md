# Review a complete action when the Event trigger is a noun

Parent revision of [KoteKomi at 7add497](https://github.com/SQLCODE917/KoteKomi/tree/7add497970c007251ce4f0e219a8484dd5fb89df), December 15, 2026.
See the [extraction improvement package](2026-12-12-extraction-improvements-agile-package.md).

## Operator outcome

The operator opens the existing Event for “charge” in “Miss Pross took charge.”
The packet shows the complete subject, exact phrase “took charge” and suggested predicate `took_charge`.
The operator can select the phrase explicitly or defer.
Keep any independently valid literal reading available.
Selecting the phrase produces one pending Assertion without a separate object.
Inspection highlights the full action and retains the original noun as the Event trigger.
The operator separately decides whether to approve the Assertion.

| Reviewed Source | Event trigger | Required subjects | Predicate | Exact phrase |
| --- | --- | --- | --- | --- |
| Miss Pross took charge. | charge | Miss Pross | `took_charge` | took charge |
| Caleb and Miriam made progress. | progress | Caleb and Miriam, separately identified on one Event | `made_progress` | made progress |

## Evidence and scope

Replay the saved December 15 diagnostic with the eight prior human readings and four controls.
The pinned Stanza and QANom outputs plus local Qwen2.5-1.5B judgments produced 3/8 complete readings.
The same specialist outputs with scripted semantic replies produced 5/8.
Both routes selected the two target nouns and left their Assertions incomplete.
Their original packets lacked subject and object spans.
A separate resemblance judgment also rejected “made” in the local Qwen run.
The noun Event still exists, so both targets can test this change without reversing that judgment.

Keep QANom at 0.45.
Freeze trigger decisions, model prompts, the expression list and identity policy.
Preserve the existing [reviewed complete action contract](https://github.com/SQLCODE917/KoteKomi/blob/7add497970c007251ce4f0e219a8484dd5fb89df/docs/2026-12-14-multiword-predicates.md).
Exclude adjective expansion, new ontology types, new model calls in production and repairs for absent Events.

## One implementation cycle

1. Reproduce both holds on the parent using captured, validated inputs and disposable Ledgers.
   Confirm the noun trigger, exact offsets, subject candidates and missing roles before editing.
   If either capture fails validation, repair the replay first.
   If a case already succeeds, record that baseline and give the change no credit for it.

2. Preserve the existing [noun construction with a complement](https://github.com/SQLCODE917/KoteKomi/blob/7add497970c007251ce4f0e219a8484dd5fb89df/packages/application/src/kotekomi_application/nominal_predicate.py#L62-L104).
   For an otherwise unresolved noun, follow its direct-object dependency to the governing verb.
   Require a single, unambiguous, same-clause link to the exact selected noun.
   Apply the [existing matcher](https://github.com/SQLCODE917/KoteKomi/blob/7add497970c007251ce4f0e219a8484dd5fb89df/packages/application/src/kotekomi_application/multiword_predicates.py#L32-L84) to that verb and the grammatical object span.
   Recover the verb’s subject using the existing title and coordination rules.
   Bind the suggestion to the original Event, exact predicate span, participant occurrences and statement evidence.
   Preserve all unrelated holds and conflicting evidence.
   If another Event already represents the same action, withhold the new offer pending disambiguation.

3. Share the derived interpretation between review and recomposition.
   The [packet validator](https://github.com/SQLCODE917/KoteKomi/blob/7add497970c007251ce4f0e219a8484dd5fb89df/packages/application/src/kotekomi_application/event_construction_review.py#L215-L229) currently expects the trigger to start the phrase.
   The [inspection code](https://github.com/SQLCODE917/KoteKomi/blob/7add497970c007251ce4f0e219a8484dd5fb89df/packages/application/src/kotekomi_application/composition_inspection.py#L83-L97) assumes the same alignment.
   Validate both the original verb-first case and the exact noun occurrence at the phrase end.
   Use source offsets and the reviewed statement to locate the phrase.
   Reject ambiguous matches, stale evidence and mismatched review identities.
   Revalidate the grammatical link when recomposing.
   Remove the object value, object identity and object span only after explicit complete-action review.
   Keep the original Event identity and trigger offsets throughout.

4. Exercise the CLI packet, decision, recomposition, SQLite persistence, reopened inspection and candidate wiki.
   Verify search under the exact predicate after simulated approval in an isolated Ledger.
   Repeat the decision and recomposition, reverse coordinated participant input order and retry after a failed write.
   Require one original Event, one pending Assertion before simulated approval, stable identities and exact evidence.
   Deferral must leave the case unresolved.
   Run focused tests, fast verification and full PR CI.

## Regression and adoption rules

| Check | Required result |
| --- | --- |
| Two target cases | Recover both on unchanged inputs in each replay. Require complete participants, exact phrase and evidence. |
| Prior eight readings | Retain every previous success. Expected minimums are 5/8 with recorded Qwen judgments and 7/8 with scripted judgments. Report separately. |
| Literal objects | Keep “the key”, “the window” and “a seat” wherever the baseline reaches review. Preserve missing Events as misses. |
| Existing complete actions | Keep “led the way” and “changed places” intact, including both participants. |
| Separate complements | Keep “with England” and “against Islamic extremism” separate. Preserve the reviewable subjects. Track the pre-existing extra “extremism” Event separately. |
| Unsupported forms | Offer no new complete action for “made steady progress”, negation, modality, attached complements or ambiguous coordination. Preserve every qualifier. |
| Evidence and duplicates | Repeat the same wording at distinct offsets. Only the selected occurrence can authorize a phrase. Reject stale spans, conflicting identities and unsupported object removal. |
| Older cases | Preserve the nine earlier complete statements in both orders and existing regression suites. |

Use one approach and at most one corrective attempt on development cases.
Stop if either target still fails or a safety regression remains.
Report the failure and retain the baseline.
Do not tune on reserved cases.

## Independent check and handoff

Freeze the implementation before choosing eight fresh clauses.
Use four supported constructions with new subjects or contexts and four contrasts covering literal objects, complements or qualifications.
Fix the inputs, order, scoring rule and both revisions before running either comparison.
Use the same captured analyses and review policy on both revisions.
Report all eight cases, including missing Events, alongside the count that actually reached noun review.
New contexts establish evidence only within the covered vocabulary.

Before the first question, save the exact sources, model revisions, raw responses, syntax, QANom scores and trigger decisions.
Include both versions’ packets, holds, resulting proposals, review inputs, scoring code and a checksum manifest.
Keep a durable private copy outside the temporary workspace.
Extract it separately and verify every checksum and replay before starting the review.
Withhold model outputs and condition labels until all readings are recorded.
Present one clause at a time and checkpoint each answer.
Keep the original sealed copy intact and store the scored results separately.

The transfer criterion is at least one additional human-confirmed complete statement attributable to the noun path.
Require no lost correct readings, newly unsupported statements, absorbed literal objects, wrong participants or duplicate Events.
If no reserved case exercises the new path, report transfer as inconclusive.
Keep any partial adoption decision separate from a successful transfer claim.

The agent owns implementation, machine checks and evidence retention.
The operator supplies new meanings, reviews both target outcomes and decides adoption and merge.
