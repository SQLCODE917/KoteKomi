# Select and reuse an exact occurrence across Events

The operator can review a second Event without changing the first Event's evidence or losing either decision.
On `9eb40b3`, text alone selected offset 132 for “prompted” instead of 373.
Reviewing “established” then tried to create the same immutable record again.
Even with the right offsets, “agreement” and “participated” share Anthropic at 262 and “announced” and “allow” share it at 817.

## Contract

Select one packet candidate by exact text and zero-based paragraph start.
Allow text alone only for a unique candidate.
Reject ambiguous or inconsistent input before writing.
Validate the full evidence selectors against the pinned representation and any stored target.
Reuse an accepted IdentityOccurrence only for the same identity ID and kind with its original EvidenceTarget and ProvenanceActivity intact.
Reject a conflicting identity or damaged reference without partial writes.
Each Event keeps its own approved construction review and reviewer.
An identical retry writes nothing.
Recomposition can still hold or create a pending Assertion ProposedChange.
Ranking, the ontology, prior decisions and Assertion approval are outside this change.

## Retention and operator check

Use one engineering day and the original 20 development statements.
Replay the 13 decisions through the CLI in original and reverse order, sharing a disposable Ledger within each capture.
Leave six deferrals and one missing Event in the denominator.
Require 13 reviews, 11 intended occurrences, no wrong offsets or write failures and the same five complete pending Assertions in both orders.
Require eight holds, no additional unsupported proposals and no accepted Assertions.
Inspect saved results after retry and reload.
For operator review, use the [review commands](operator-ingestion.md) on a copy of the captured run.
Try Anthropic without a start, then select 262 for both “agreement” and “participated”.
Verify the first command asks for a start and the two saved reviews have different IDs and the same evidence ID.

## Development replay

The implementing agent replayed the operator's original choices on captured inputs from run `igr_c4b8a09978114e49bb63e8c7df73a005`.
The comparison uses the same 20 development statements as [the recipient correction](2026-12-12-complete-recipient-action.md).
Each order started with one disposable Ledger for paragraphs 0008 and 0011 and another for the separate 0015 capture.
The replay reused validated paragraph inputs within each capture.
It ran packet inspection, decision, retry and recomposition through the CLI and reloaded the saved inspection from disk.
The captured SQLite regression also exercises uncached packet reads with two reviewers.
Neither replay calls a model.

| Revision and order | Reviews saved | Wrong starts among saved reviews | Write failures | Complete pending Assertions | Holds |
| --- | ---: | ---: | ---: | ---: | ---: |
| 9eb40b3 original | 9 | 2 | 4 | 4 | 5 |
| 9eb40b3 reverse | 9 | 1 | 4 | 5 | 4 |
| This change, original | 13 | 0 | 0 | 5 | 8 |
| This change, reverse | 13 | 0 | 0 | 5 | 8 |

The earlier isolated replay could save each review in a fresh Ledger and selected five wrong starts.
The shared baseline above counts wrong starts only for reviews that reached storage.
The two orders exercise the same cases.

| Paragraph | Exact candidate | Start | Event triggers in operator order |
| --- | --- | ---: | --- |
| 0008 | `Department  of  Defense` | 373 | prompted |
| 0008 | `Department  of  Defense` | 132 | established |
| 0011 | Anthropic | 262 | agreement, participated |
| 0011 | Anthropic | 817 | allow, announced |

Both orders produced the same review IDs and 11 distinct IdentityOccurrence IDs.
Repeating the decisions left evidence, reviews, occurrences, provenance and proposals unchanged.
After recomposition, the pending Assertions for established, integrated, criticized, the Hegseth announcement and authorized retained their reviewed subjects, predicates and objects.
Their evidence replayed and the saved inspection showed one pending proposal per Assertion.
The selected owner in “prompted” still cannot stand in for the cause.
The reported permission in “allow” still held.
Six deferrals and the missing second contract remained unchanged.
No unsupported proposal or accepted Assertion appeared.
This meets the review reliability target on these captures.
The best previously demonstrated extraction count remains five of 20.
Generalization and human review time were not measured.

## Cleanup inventory

This change puts candidate matching on the packet, shares evidence validation and reuse between statement and mention, and removes an unnecessary type cast from the test Ledger.
The operator workflow example now uses the classifications accepted by the parser.

| Follow-up | Observed source of duplication or risk | Check before changing it |
| --- | --- | --- |
| Load the packet once per decision | `cli.py` builds a packet to select a candidate and `event_review_workflow.py` rebuilds it before writing. | Move resolution into the workflow while preserving validation of the pinned input and checking for concurrent reviews inside the transaction. |
| Keep review commands together | The parser, dispatch and handlers for Event review sit far apart in `cli.py`. The operator workflow repeated a stale list of classifications. | Group the commands in a Pipeline module and exercise help, exit codes and examples against the same parser. |
| Preserve what the operator selected | `event_construction_review.py` turns a displayed candidate back into a GroundingCandidate with fixed eligibility and ambiguity flags. | Trace which HP-3 facts survived selection and separate them from the human decision before changing candidate coverage. |
| Limit Ledger reads | Packet construction lists all occurrences for accepted IDs and the SQLite Event lookup loads all reviews. The new evidence lookup filters JSON in SQLite and has no dedicated index. | Measure a populated Ledger before adding an index or changing which accepted identities are shown. |
| Document evidence ID rules together | The statement hashes joined fields and the mention hashes sorted JSON. Both now compare the full canonical selectors before reuse. | Preserve existing review links and test both ID recipes before any consolidation. |

## Local identity decisions

An eligible Source mention and a correct external identity are separate decisions.
The original review handler constructed a knowledge base match with fixed eligibility and ambiguity flags even when the operator supplied a local name.
Keep the captured eligibility and ordered evidence with each exact mention internally.
Preserve the existing packet display, selection rule, identity IDs, acceptance checks and per-Event provenance.
Record `basis=operator` on a local occurrence proposal and `basis=grounding` on a proposal derived from an external match.
Missing, NIL or competing alternatives must block automatic identification while leaving an eligible exact mention available to the operator.
A reviewer must still supply a local name or existing ID.
A decision binds no Wikidata ID.

Use the [shared replay](#development-replay) as a regression check.
Require the same thirteen reviews and eleven occurrences in both orders with no change in the five pending Assertions.
Inspect the approved occurrence proposals for the operator basis and leave automatic acceptance disabled.
