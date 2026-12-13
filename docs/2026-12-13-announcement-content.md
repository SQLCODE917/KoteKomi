# Preserve what an Organization announced

## Decision

Reviewing D13 in the [captured passage](../packages/pipelines/tests/fixtures/ipi_promotion/README.md) already identifies Anthropic.
The packet omits the reported clause and the time.
Recomposition blocks with `missing_object`.
Both stages look for noun objects, while the parser attaches the content as a clausal complement (`ccomp`).
The parser also attaches the month without a preposition and includes two citation markers under the clause.

Prioritize this case over new candidates because the reviewed subject already resolves.
The partnership case also requires coordinated counterparts and separating a participant from a deadline.
Leave that work separate.
This cycle extends [noun announcements](2026-11-11-complete-announcement-statements.md) and preserves the [recipient and action](2026-12-12-complete-recipient-action.md) behavior.

## Contract

The operator opens the packet, selects the exact Anthropic occurrence and records the predicate and classifications.
The Application Layer derives one contiguous object value from an independent announcement with one explicit “that” clause.
Show identical content in the packet, pending Assertion and saved inspection.
Keep embedded subjects, negation, modality and actions inside the reported words.
Exclude trailing citation markers and preserve “The following month” on the announcement without resolving a date.
Keep D14 held. The Source does not establish that customers obtained access.
Hold ambiguous, nested, competing or disconnected complements.
Require the reviewed statement evidence to cover the proposed content.
Retry creates no duplicate ProposedChange and accepts no Assertion.

## Bound and retention

Use one engineering day, one diagnostic and one implementation approach with at most one correction.
Replay the frozen decisions on the same 20 development statements in both orders against `2aad34e`.
Require D13 plus the five earlier successes, no new unsupported proposals, no evidence drift and no accepted Assertions.
Keep deferrals and the missing Event in the denominator.
Revert an unsuccessful implementation and report the blocking condition.
Use no live inference, ranking change or new ontology type.

## Evidence and operator review

The operator supplied the readings and original decisions before implementation.
The implementing agent replayed the decisions and compared saved proposals with those readings.
This uses [the same development set](2026-12-12-extraction-improvements-agile-package.md) from three paragraphs of one Document.
Each condition used one disposable Ledger per capture, first in original order and then in reverse on fresh copies.
The review commands reused validated paragraph inputs within each capture.
The agent reloaded saved inspection from storage and validated evidence after retry.
The captured integration test also exercises the normal input loads.

| Result in either order | Baseline | This change |
|---|---:|---:|
| Complete pending Assertions | 5 | 6 |
| Held after a decision | 8 | 7 |
| Deferred | 6 | 6 |
| Missing Event | 1 | 1 |
| Unsupported proposals | 0 | 0 |
| Accepted Assertions | 0 | 0 |

Both versions saved 13 decisions at 11 distinct occurrences with the reviewed offsets.
The five earlier successes kept their Assertion IDs and object values.
D13 changed from `missing_object` to a single pending proposal.
D04, D07, D09, D10, D14, D15 and D19 kept their holds.
The local retention threshold passed. This comparison measures neither general accuracy nor human effort.

For UAT, inspect Event `sge_f0a94a06c92f413d59292674` in paragraph 0011 of the capture.
The complete statement covers paragraph offsets [796, 903).
The following fields describe the saved proposal.

| Field | Value |
|---|---|
| Subject | Anthropic, Organization at [817, 826) |
| Predicate | announced |
| Object value | that it would allow national security customers to use Claude Gov. |
| Time | The following month |
| Polarity and modality | Affirmed and actual for the announcement |
| Review status | Pending |

The parser treats “Gov.” as one token. The object ends there, before the numbered references.
Confirm the wording distinguishes the announced intention from an effective permission.
The separate “allow” Event produced no Assertion.
Recomposition rejects earlier reviews whose statement evidence ends at “announced”.
This change leaves the original review intact and provides no migration of those decisions.
