# Preserve a Quoted Speaker and Statement

- Status: Active
- Tracker: [Whole-Document intelligence coverage](https://github.com/SQLCODE917/KoteKomi/issues/47)
- Prior slice: [Source name admission](2026-12-16-johnson-county-name-admission.md)

## Outcome

The operator can review a reporting Event with its exact speaker and quoted content.

The fixed Johnson County release contains this statement:

> 'Our community is full of passionate people, strong organizations, and innovative solutions,' said Jamie Gade, Social Determinants of Health Coordinator.

KoteKomi must offer `Jamie Gade` as the Event subject.

KoteKomi must offer the complete quoted sentence as the Event object.

The descriptive title remains Source content and does not become a second speaker.

The Pipeline creates no accepted Assertion without operator review.

## Current Failure

Stanza attaches `Jamie Gade` to `said` as `nsubj`.

Stanza attaches the quoted clause to `said` as `ccomp`.

The general source-grounded selector rejects the appositive title beside the speaker.

The selector also excludes `ccomp` from ordinary object roles.

The review packet therefore shows neither speaker nor quotation.

## Boundary Contract

The Application Layer recognizes a direct quotation only when pinned linguistic evidence supplies all four conditions:

- the Event head uses the existing reporting-predicate vocabulary;
- the reporting head has exactly one grammatical subject;
- the reporting head has exactly one `ccomp` content head;
- matching quotation marks enclose the complete `ccomp` subtree.

The speaker range includes its exact proper name.

An appositive title remains outside the speaker range.

The quotation range includes its opening and closing quotation marks.

Candidate inventory, source-grounded selection, and composition reuse this one typed interpretation.

Unquoted complements continue through the existing general route.

Ambiguous or incomplete quotation shapes remain held.

## Evidence

Focused tests must preserve the captured Johnson County dependency shape.

One negative test must keep an unquoted `ccomp` outside this route.

The existing source-grounded selection, composition, and operator-journey regressions must pass.

The fast verification gate must pass before review.

The bounded whole-Document comparison must use `gpt-5.4-mini-2026-03-17` on the approved public fixture.

The comparison must preserve the fixed 15-unit and 25-item population from #47.

Human UAT decides whether the resulting speaker, quotation, omissions, and additions match the Source.
