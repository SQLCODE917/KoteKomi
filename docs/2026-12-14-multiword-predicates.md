# Keep reviewed multiword predicates intact

## Decision

The operator approved a complete action with no separate object.
On `ebaafad`, “Starbuck and Queequeg changed places” and “Emma Willard and Mary Lyon led the way” have the correct participants.
Both verbs have grammatical objects. The parent assigns those nouns to the Assertion object even if the reviewer supplies the full action as predicate.
The reviewed actions are “changed places” and “led the way”.
“Laurie and Jo rowed one boat” separately needs number handling.
It cannot repair these two failures.

Use one bounded cycle, one diagnostic, one approach and at most one corrective attempt.
Replay those two reviewed clauses with a whole predicate on the parent.
If the object persists, change review and composition together.
If the parent already suppresses it, change only recognition and inspection.
If the replay is inconclusive, require a failing production journey first.
Use existing parsers and fixtures without paid inference or new instrumentation.

## Contract

Offer only a source-exact, contiguous action in a simple active clause.
Use lexical evidence with syntax. A verb followed by a noun alone cannot distinguish an idiom from an ordinary object.
Keep the literal reading available. Do not consume modifiers, complements or other participants.
Retain existing nominal predicates that have a separate object.

Choosing the offered predicate in review binds the phrase to the statement and participants.
Revalidate it during recomposition. Keep one original Event and one pending Assertion on retry.
Keep the exact phrase, canonical search predicate, statement evidence and review identity.
No separate object or object span exists for a complete action.
Inspection must show the phrase and reject conflicting evidence.
Ordinary Assertions still require one object. An unreviewed phrase cannot bypass this requirement.

## Verification and stopping point

Both reviewed examples must pass through the CLI, storage, retry and inspection.
Preserve the previous nine successes in both orders and the earlier reviewed constructions.
Verify literal readings, conflicting identities, qualifiers, incomplete phrases and rejected review references.
Freeze before choosing four new affirmative clauses and four contrasts from independent prose or controlled edits.
Shuffle once with seed `kotekomi-multiword-v1`.
Compare unchanged parses, supplied references and the displayed recommendation on each revision.
Record missing triggers, holds and unsupported actions. Check persisted proposals separately.
Keep results sealed until the operator has supplied all readings.
Require at least two of four complete affirmative cases, no false absorption of a meaningful object, no wrong participants or unsupported actions and no duplicate Events.
Assess transfer only within the covered constructions. No tuning on reserved cases.
The operator decides UAT and adoption.
