# Improve the Assertions an operator can review

## Decision after the blinded review

**Target not met for [ranked identity review](2026-12-12-review-ranked-identities.md).**
Keep the ranking display out of production.
The operator read the passages before choosing participants and reviewed the packets with version labels hidden.
The implementing agent assisted with presentation, recorded the choices and replayed them through the CLI.
The frozen comparison used `15df21d` and [the ranking experiment](https://github.com/SQLCODE917/KoteKomi/pull/23) at `ccef3db`.
One Document supplied 20 statements, including five earlier cases and 15 new ones.
There were 19 Events to review in each condition and one missing Event.
These comparisons used stored inputs without new inference.

| Measure | Baseline | Ranked first pass | Ranked after correcting Amodei |
| --- | ---: | ---: | ---: |
| Correct choices of 19 | 11 | 8 | 9 |
| Wrong choices | 2 | 1 | 0 |
| Deferrals | 6 | 10 | 10 |
| Wrong offsets among saved choices | 5/13 | 0/9 | 0/9 |
| Complete pending Assertions of 20 | 4 | 3 | 4 |
| Unsupported pending Assertions | 0 | 1 | 0 |

The operator corrected Mark to Dario after the first pass.
Keep that sensitivity check separate from the original comparison.
Neither pass gained a complete statement.
Both lost correct choices, so fewer wrong choices alone fail the narrower retention rule.
The original versions each recovered zero of the 15 new cases.
One lacked an Event, four lacked both selected roles, two had boundary failures and four had only a subject.
Of the four with both roles, two had time or place warnings, one lost the permitted action and one remained blocked by attribution after resolving the pronoun.
A different identity display could not repair those omissions.
No inference about effort or transfer follows from this one review.

## Current baseline and priorities

The operator authorized a separate bounded [announcement correction](2026-12-13-announcement-content.md) after the identity work.
On `2aad34e`, the 20-statement replay reproduced the five complete pending Assertions below.
The correction recovered D13 in both orders, preserving the earlier five and leaving D14 held.
The operator accepted the announcement correction and merged [#34](https://github.com/SQLCODE917/KoteKomi/pull/34).
The blinded ranking result remains closed.

The operator then authorized [D07](2026-12-13-coordinated-partners.md).
On `a909894`, both review orders reproduced six complete pending Assertions.
Preserving both partners and their time bound raised this count to seven without additional unsupported proposals.
The operator accepted both partners and merged [#35](https://github.com/SQLCODE917/KoteKomi/pull/35).

The operator authorized [D10](2026-12-13-shared-participation.md) to recover both the shared subject and the activity.
The same comparison on `6af6957` reproduced seven complete pending Assertions.
The Candidate inventory already contained both exact phrases.
Both orders now produce eight complete pending Assertions with no unsupported proposals.
D09 and D10 reuse the same Anthropic occurrence with separate evidence. D09 stays held.
The operator accepted D10 and merged [#36](https://github.com/SQLCODE917/KoteKomi/pull/36).

The operator authorized [D09](2026-12-13-nominal-event-arguments.md) with an independent transfer check.
On `f2aee87`, both review orders reproduced the eight complete pending Assertions.
The stored Event “agreement” has a proposed nominal head, a supporting verb and an attached counterpart.
The current correction binds both parties and preserves the time without assigning the evaluation to the agreement.
Both orders now produce nine complete pending Assertions. Only D09 changed.
The [independent D09 check](https://github.com/SQLCODE917/KoteKomi/pull/37) recovered four of six affirmative clauses across four new pairs with no unsupported affirmative claims on six controls. The operator accepted and merged #37.
Four controls contained useful refusals, plans, denials or deliberation. The noun probe withheld all four.
The operator authorized [action complements](2026-12-14-action-complements.md) to preserve those meanings through review.
The parent reproduced nine complete pending Assertions in both orders.
The operator accepted and merged [#38](https://github.com/SQLCODE917/KoteKomi/pull/38).
It recovered all four reviewed actions and three of six fresh affirmative clauses.
All six edited controls remained held.
The operator authorized [subject boundaries and honorifics](2026-12-14-subject-honorifics.md).
All three affirmative misses started at subject selection.
Two have separate complement limitations.
The operator accepted and merged [#39](https://github.com/SQLCODE917/KoteKomi/pull/39) after four new complete statements and four held contrasts.
The operator accepted [#40](https://github.com/SQLCODE917/KoteKomi/pull/40) for [coordinated subjects](2026-12-14-coordinated-subjects.md).
Three of six original clauses were complete. Two more had correct participants but split the action.
The operator authorized [reviewed multiword predicates](2026-12-14-multiword-predicates.md) without a separate object.
The operator accepted the two reviewed actions and merged [#41](https://github.com/SQLCODE917/KoteKomi/pull/41).
The original blind comparison remains unscored because the sealed outputs were lost.
The [noun Event review](2026-12-15-noun-event-review.md) extends review to an existing noun trigger.
The operator can choose “took charge” or “made progress” with no separate object.
The verb supplies the subjects while the selected noun keeps its Event identity.
The operator accepted and merged [#42](https://github.com/SQLCODE917/KoteKomi/pull/42).
Complete pending Assertions rose from two to four of eight on fresh clauses.
Three Sources lost text before extraction.
The next change addresses [short PDF pages](2026-12-15-short-pdf-text.md) and measures stored wording separately.
The similarity classifier and adjective modifiers remain separate.
Shared surnames and relative clauses remain separate.
D19 still requires a separate treatment of purpose and sequence.
The agent verifies the implementation. The operator supplies the reserved readings and decides adoption after UAT.

## Earlier baseline and priorities

[Complete recipient actions](2026-12-12-complete-recipient-action.md) recovered the DHS authorization in D11 and preserved the previous four successes.
[Exact occurrence reuse](2026-12-13-exact-occurrence-reuse.md) resolved the five wrong offsets and removed the dependence on review order that isolated Ledgers concealed.
At the merge of [#28](https://github.com/SQLCODE917/KoteKomi/pull/28) into `ccfc83c`, the shared replay baseline is 13 saved reviews, 11 occurrences, five complete pending Assertions, eight holds, six deferrals and one missing Event.
Both orders gave zero unsupported proposals and zero accepted Assertions.
Use a shared disposable Ledger per capture and condition for subsequent comparisons.
Preserve the first-pass result above as historical evidence.

1. Separate explicit local identification from external grounding while keeping the reviewed offsets and saved outcomes fixed.
2. Evaluate supplemental identity coverage independently of contextual type diagnostics.
   Keep type conflicts advisory and existing rankings unchanged.
   Count recovery on an independently selected snapshot, collisions and newly misleading options before scoring any human benefit.
   A hand-selected company list establishes lookup behavior only.
3. Keep shared-subject work paused.
   Supplying Anthropic for “participated” still left the evaluation phrase outside the object selection.
   Revisit only when a bounded correction can carry that phrase through recomposition.
   Competing interpretations remain untested and frame selection is still inactive.

The original scope and stopping rules below remain the record of the comparison.
Keep the [Pipeline improvement policy](agent/pipeline-improvement.md) and existing approval gates.

## Original rationale

The operator opens an Event packet, identifies a participant and records a decision.
Recomposition proposes an Assertion, one atomic statement, for separate approval.
The operator checks the statement and its evidence in saved replay.
A bad external match can distract the operator even when the correct local identity is clear.

I inspected the three development paragraphs in the [promotion capture](../packages/pipelines/tests/fixtures/ipi_promotion/README.md) and [announcement overlay](../packages/pipelines/tests/fixtures/announcement/README.md).
They come from one Document and one ingestion.
Parsing the three stored HP-3 previews with `HybridEntityGroundingPreview` gave these counts.

| Preview prefix | Mention occurrences | Multiple ranked entries | First entry NIL |
| --- | ---: | ---: | ---: |
| hgp_f496 | 10 | 4 | 7 |
| hgp_d942 | 30 | 23 | 7 |
| hgp_b462 | 13 | 4 | 9 |

NIL means the linker proposes no external identity.
All 53 first entries lack a label.
The packet falls back to the occurrence text, hiding even a populated Wikipedia title.
Eight occurrences of Anthropic rank “Anthropic principle” first, with scores from 0.8263 through 0.9042.
The [reviewed exclusion](hp3-entity-grounding-gold-v1.json) identifies Q240581 as an incorrect company match.
This establishes a mismatch in candidate evidence.
It establishes neither eight wrong operator decisions nor eight recoverable Assertions.

The [November diagnostic](2026-11-06-ipi-02-baseline-diagnostic-and-ranking.md) predates later selection and composition changes.
Its aggregate counts cannot establish current opportunity.
The checkout provides scoped fixtures, not the entire operator history or independent assessment.
Preserve the original state and use isolated Ledger and Archive copies.

## Four candidate investments

The limits below are proposed ceilings per cycle, including setup, assessment and one corrective attempt.
Allow at most 30 minutes of each budget for measurement setup.
Use one diagnostic and one implementation approach per cycle.
A negative diagnostic closes the approach without building it.

| Order and mechanism | Bounded diagnostic and production change | Cost ceiling and stop rule |
| --- | --- | --- |
| 1. [KAZU](https://github.com/AstraZeneca/KAZU) disambiguation | Replay ranked alternatives through Event review. Test whether a human can correct more identities or avoid misleading recommendations while retaining complete Assertions. | 1 engineering day, 20 statements, no model calls. Stop if retained evidence cannot distinguish any decisions. |
| 2. [pyBART](https://github.com/allenai/pybart) shared subjects | In [selection](../packages/application/src/kotekomi_application/source_grounded_selection.py), supply the reviewed missing subject of a coordinated verb. If composition can benefit, propose only an unambiguous shared subject. Preserve explicit subjects and clause boundaries. | 1 day, 20 statements, no model calls. Stop if every repaired subject still leaves an unusable statement. |
| 3. [OneIE](https://github.com/ej0cl6/TextEE/tree/main/TextEE/models/OneIE) competing interpretations | For one ambiguity class in selection, substitute the reviewed set of roles from existing candidates. Compare current selection with at most three valid combinations, including abstention. Keep the same candidates and compare whole sets against independent choices. | 2 days, 20 statements, no new model calls. Stop if correct sets are absent or existing constraints cannot distinguish them. Avoid a second graph store. |
| 4. [Eidos](https://github.com/clulab/eidos) frame examples | Check whether a corrected frame changes an operator result. Only on an active path, compare existing definitions with one contrasting pair of examples for one confused frame pair. Keep model, prompts outside that change and other stages fixed. | 1 day, 12 statements, at most 24 fresh generation calls total. Stop before inference if the production consumer is absent or the comparison exceeds budget. |

The three captured parses contain one subjectless verbal conjunct tagged exactly `conj`, “participated” after “reached”.
Its evaluation phrase is an oblique dependent.
Sharing the subject alone can still leave the object missing.
Test that downstream consequence first.
For competing interpretations, check the January 2025 qualifier on Amodei's opposition versus the embedded rescission in the [reviewed examples](hsq-source-grounded-proposition-gold-v1.json).
These examples remain development material.

[Normal ingestion](../packages/pipelines/src/kotekomi_pipelines/hybrid_document_ingestion.py) passes `governed_enrichment_requested=False`.
The [Event semantics use case](../packages/application/src/kotekomi_application/hybrid_event_semantics_preview.py) returns before frame selection.
All three captured previews together contain 30 source-grounded Events and zero semantic Events.
Defer item 4 under this configuration.
Turning on the full enrichment path would change the experiment and requires its own scope decision.

## Decide from paired outcomes

1. Before changing behavior, freeze the revision, runtime, resource identities, passages and statement IDs in this package.
   A human reads complete Source passages and records required meaning, acceptable omissions and genuine ambiguity independently of predictions.
   Include unchanged successes, difficult cases and statements with no detected Event.
   Use development inputs only for design.
2. Trace each failure to the first consequential decision using saved stage outputs, model responses, parses and review records.
   Validate captures through production readers.
   Replace only the suspected decision with a reviewed answer on a disposable copy.
   Count newly reachable statements with all other decisions fixed.
   This bounds opportunity for that substitution on those inputs.
   Human choices can change, so packet-only changes need paired human review.
3. Compare current production with the candidate on identical inputs and isolated state.
   Hold provider and snapshot fixed within a comparison.
   Replay deterministic changes and rerun only changed inference boundaries.
   Randomize presentation order and conceal version labels during assessment.
   Record reviewer, agent assistance, exclusions fixed in advance and missing evidence.
4. Count each frozen statement once.
   A success needs a persisted pending Assertion ProposedChange visible in replay, faithful to participants, predicate, essential complements, polarity, modality, attribution, time, place and evidence.
   Match the proposal to its construction review.
   Keep misses, holds and unfinished attempts in the denominator.
   Count unsupported extra proposals separately.
   Report both success rates, recovered and lost successes, new errors, holds, calls and maintenance cost.
   Claim effort savings only from timed human work including failed attempts and waiting.
5. For each item report its mechanism separately, respectively wrong recommendations versus coverage, subject recovery, exact role sets and frame confusion.
   Report discordant pairs by Document and raw counts for small samples.
   Use unseen Documents withheld from implementers for any transfer claim.
   Never reuse inspected cases as fresh validation.

## Retention and stopping

Adopt through normal review if at least one more statement succeeds after subtracting losses, with no increase in unsupported proposals.
One net recovery in twenty is five percentage points at the largest planned sample.
That is a proposed local benefit threshold for bounded changes, not an accuracy estimate.
Item 1 also permits the narrower packet benefit defined in its TDD.
For any other partial gain require explicit review of a separable demonstrated benefit.
Reject changes that bypass review, misbind evidence or silently change accepted state.
Keep ordinary semantic errors in the comparison even when individual examples remain imperfect.

On inconclusive evidence, missing inputs or budget exhaustion, leave production unchanged unless a narrower benefit qualifies.
Revert unsuccessful code and remove temporary probes.
Record implementation checks, demonstrated capability, package target and limitations separately here.
Mark a missed target as `Target not met` and request a scope decision.
After retention, rebaseline and rank remaining failures by recoverable statements, risk, cost and evidence.
The package permits at most two production cycles.
A third cycle needs explicit scope approval.
The first comparison is closed.
Any further comparison needs its own baseline and explicit retention decision.
