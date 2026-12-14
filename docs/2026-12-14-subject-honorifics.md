# Preserve an honorific in the reviewed subject

## Decision

The operator accepted the action complement change and authorized this correction.
On `62697d0` the selector rejects “Mrs. Weston”, “Mr. Woodhouse” and “Mr. Grant” before composition.
The parser treats the prefix as a proper noun attached to a name.
The existing rule for descriptive titles expects a common noun.
Changing the tag alone selects the surname and loses the full reviewed occurrence.
Changing model ranking cannot correct that boundary.

Use one production cycle within one engineering day, with one diagnostic, one approach and at most one correction.
Keep the separate participle and punctuation checks intact.
Keep the ontology, inference, identity creation rules and occurrence reuse unchanged.

## Contract

The Application Layer selects one existing constituent containing the honorific and the complete proper name.
Require an adjacent, recognized personal prefix attached to a subject by a descriptive dependency.
Keep ordinary descriptive titles on their existing path.
Reject stacked, disconnected or ambiguous titles.
Keep coordination and ownership safeguards.

The Pipeline marks both the full subject and the exact complete name within it as subject candidates when ingestion offers them.
The operator selects one occurrence.
Keep its original offsets and text.
Never synthesize an identity, expand a partial match or equate separate occurrences by spelling.
Retain the whole subject in the statement evidence and saved composition.
A title alone, part of a longer name or conflicting identities cannot establish the subject.

## Checks and decision

Replay all twelve previously reviewed clauses with their original syntax.
Require three corrected subject boundaries and one additional complete pending Assertion.
“Mrs. Weston proposed having no regular supper” must survive review, retry and saved inspection with either exact occurrence.
The proposal leaves the supper unresolved.
Woodhouse and Grant must still stop at their unsupported complements.
Preserve the three other successful clauses, six safe holds, four earlier reviewed action complements and nine original successes in both review orders.
Require zero duplicate or unsupported Assertions.

Freeze the code before selecting four new affirmative clauses from independent public-domain prose.
Use four distinct titled subjects and four edited contrasts with competing or misplaced names.
Select by wording before parsing, retain all misses, shuffle with seed `kotekomi-titles-v1` and obtain the operator's blind readings.
Compare identical local analyses with supplied occurrence references, separate from the saved review checks.
Require at least three of four full subject boundaries and two complete statements, with at least one gain over the parent.
Count no wrong subject, duplicate or unsupported assertion as acceptable.
Report abstentions separately.
No tuning on these cases.
The operator decides acceptance after UAT.

## Development evidence

On the twelve earlier clauses, both revisions used the same local syntax and head candidates.
The three missing subjects now retain the full titled phrase.
Mrs. Weston's proposal brings the total to four complete affirmative statements.
All six contrasts remained held.
Woodhouse and Grant reached the independent action checks and remained held.
The qualifying modifier in “newly married” and the punctuation in “plum- tree” remain separate work.

With controlled paragraph layouts and model replies, the operator workflow offered the supplied occurrence in each run.
Separate Ledgers for “Mrs. Weston” and “Weston” each produced one pending Assertion after review and retry.
Both preserved “Mrs. Weston proposed having no regular supper” and the verb “having” as content.
The four earlier reviewed action complements still produced one pending Assertion each.
Both orders of the original twenty decisions reproduced the nine complete proposals and all prior holds, deferrals and missing Events.
These checks measure composition and reviewed persistence.
They do not measure live candidate recall or owner acceptance.
