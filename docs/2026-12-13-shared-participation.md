# Preserve the subject and activity of a coordinated participation statement

## D10

The operator read the [captured passage](../packages/pipelines/tests/fixtures/ipi_promotion/README.md) as a statement that Anthropic participated in a nuclear information safety evaluation.
The agreement and the participation share a subject. The passage leaves the agreement's topic unspecified.
The operator approved the participation reading without a separate time qualifier.

On `6af6957`, the Candidate inventory contains both exact phrases.
The selector sees neither as a direct subject or object of “participated”.
The packet shows only the trigger as evidence and flags an unsupported time or place.
Recomposition stops at empty selection.
A different identity ranking cannot recover those missing roles.

## Contract

Use the stored parse to recover the named subject of the first verb and the complete “in” phrase of the second verb together.
Require an unambiguous affirmative coordination with the same subject and a supported activity.
Retain the original Source offsets. The operator still selects the identity and approves the predicate.
The intervening agreement belongs in the contiguous quotation only.
Do not copy the first verb's object, counterpart or time into the second Assertion.
Reject partial selection, a competing subject, alternatives, uncertain scope and ambiguous time or place.
Keep earlier evidence intact. A review of the trigger alone cannot authorize a longer statement.

## Limits of the correction

The Application Layer handles “had … and had participated in …” with a single proper name, including compound names.
It recognizes a simple noun phrase headed by “evaluation”, “assessment” or “review”.
This narrow vocabulary keeps a location or time from becoming an activity.
An opening “in” or “during” phrase headed by “administration”, “term” or “tenure” can remain with the first verb.
Other constructions retain their existing behavior.
These checks introduce no new ontology types.

Both roles require exact Candidates. The review packet uses the existing subject-first ordering.
Recomposition checks the selected phrases against the same parse before resolving the subject.
The subject can reuse a reviewed occurrence. The activity remains the full Source text.
The Pipeline saves the proposed Assertion for inspection after validating the reviewed quotation.

## Bound and acceptance

Compare the [same 20 development statements](2026-12-13-coordinated-partners.md) in both review orders.
Use one diagnostic and one implementation approach with at most one correction in one engineering day.
Retain only if D10 adds one complete pending Assertion to the previous seven without losing their evidence or adding unsupported proposals.
Keep the missing Event and six deferrals in the denominator.
Use captured inputs only. Leave ranking, external identity lookup, the ontology and the separate agreement Event unchanged.
Revert an unsuccessful correction and report any remaining blocker.

## Operator review

Use the [captured regression](CHECK_PLAN.md#25-shared-participation) for Event `sge_9ca65e5cc36e7f3e0665b235` in paragraph 0011.
Review Anthropic as an Organization, then recompose and inspect the saved proposal.
Check the following paragraph offsets with exclusive ends.

| Field | Expected value | Range |
|---|---|---|
| Subject | Anthropic | [262, 271) |
| Predicate | participated | [334, 346) |
| Object | in a nuclear information safety evaluation | [347, 389) |
| Evidence | Anthropic had reached an agreement with the AI Safety Institute and had participated in a nuclear information safety evaluation | [262, 389) |

Expect one pending proposal after retry, no accepted Assertion and no claim about the agreement's topic.

## Verification

The operator supplied the readings and decisions. The implementing agent replayed the same reconstructed unranked sequence as D07.
The available export contained 24 of 38 paired responses. Saved packets, prior readings and deferrals supplied the remaining choices.
Each review order used disposable Ledgers for the two captures. Replay reused validated paragraph inputs within each capture.
The regression in the Pipeline tests loads the capture through the normal review workflow.
This comparison covers three paragraphs of one Document. It measures neither general accuracy nor operator effort.

The captured test on the parent failed because the packet exposed no subject.
A separate check reopened a disposable review saved on the parent with just “participated” as evidence.
Recomposition on this branch rejected the changed evidence, left the review intact and saved no Assertion proposal.

| Result in each order | Parent | Candidate |
|---|---:|---:|
| Complete pending Assertions | 7 | 8 |
| Held after review | 6 | 5 |
| Deferred | 6 | 6 |
| Missing Event | 1 | 1 |
| Unsupported proposals | 0 | 0 |
| Accepted Assertions | 0 | 0 |

Only D10 changed. The seven earlier proposals retained their IDs, objects, qualifiers and evidence.
All 13 reviews kept their intended offsets across 11 distinct occurrences.
D09 and D10 shared the Anthropic occurrence with separate statement evidence.
The CLI presented the selected D10 subject first. Candidate membership stayed the same.
Retry and reloaded inspection preserved one pending participation proposal.
D04, D09, D14, D15 and D19 stayed held. D20 still lacks an Event.
The local improvement meets the retention threshold pending operator UAT.
