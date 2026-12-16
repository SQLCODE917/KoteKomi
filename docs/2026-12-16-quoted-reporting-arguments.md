# Preserve a Quoted Speaker and Statement

- Status: Awaiting human UAT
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

## Whole-Document Result

The [bounded run](https://github.com/SQLCODE917/KoteKomi/actions/runs/49898044893/job/153776837488) evaluated activation commit `bb185ce54bdfb0af680b581c36649f21108c0d3e`.

All 15 fixed source units reached analysis.

The `said` review packet now has `Jamie Gade` as its exact subject and the complete first quotation as its object:

> 'Our community is full of passionate people, strong organizations, and innovative solutions,'

The appositive title is not a second speaker.

The packet remains held at `assertion_inputs_unavailable` for operator decisions.

No Assertion was proposed, accepted, or made retrievable.

The agent assessment therefore identifies item 13 as the sole fully source-shaped review candidate, subject to human UAT, while accepted and retrievable recall remain 0/25.

Automatic candidate yield is 1/14 informative units; accepted and retrievable yield remain 0/14.

### Source versus Ledger

| Source population | Live Ledger result |
|---|---|
| Units 01–08 · items 01–12 | Prior readings are unchanged. The motto, letterhead relations, release/date meaning, contact relation, announcement, mission, priorities, assessment method, and vision remain absent or incomplete. Jamie Gade's contact occurrence survives, and `provides` offers `HealthyJoCo's CHIP` plus the roadmap text without completing compound item 09. |
| Unit 09 · items 05, 13–16 | One exact Jamie Gade Actor is proposed. The `said` packet now preserves Jamie Gade and the complete first quotation, making item 13 the UAT candidate. The title relation in item 05 and the later quoted meanings in items 14–16 remain incomplete because this slice does not join following sentences to the first quotation. |
| Unit 10 · items 17–18 | `invites` keeps HealthyJoCo and all community members, but exploration, participation, and plan availability remain incomplete. |
| Unit 11 · items 19–22 | HealthyJoCo and Johnson County Public Health survive as Organizations. Leadership, purpose, commitment, and contact invitation remain incomplete. |
| Unit 12 | The end marker reaches analysis. No intelligence is expected. |
| Units 13–15 · items 23–25 | The information link, follow instruction, address, general phone, and fax remain incomplete. `Facebook and Instagram` is incorrectly proposed as one Organization rather than preserved as channels. |

The run proposed 41 distinct source-positioned Events, one Actor, three Organizations, and zero Assertions.

There are no duplicate Actor or Organization proposals for Jamie Gade, HealthyJoCo, or Johnson County Public Health.

The unsupported `Facebook and Instagram` Organization is an agent judgment, not a human decision.

Prior source readings and operator decisions are unchanged.

## Participant Access and Held Cases

Expected participant access with statement evidence remains 0/8 for Johnson County Public Health, 0/1 for Danielle Pettit-Majewski, 0/6 for Jamie Gade, and 0/7 for HealthyJoCo: 0/22 overall.

All four graph queries report `knowledge_graph_seed_missing` because there is no accepted identity and statement path.

The proposed identity evidence reconciles three Johnson County Public Health occurrences, five HealthyJoCo occurrences, and one Jamie Gade occurrence.

Danielle Pettit-Majewski has no proposal.

Conditional participant access is inapplicable without an accepted statement.

Of 15 analyzed paragraphs, nine completed their stages and six retained a partial standing-fact gap.

The `said` packet and every other Event packet remain held for human input or a typed unsupported boundary.

## Model, Controls, and Cost

The run used only `gpt-5.4-mini-2026-03-17` through the repository `OPENAI_API_KEY` on the approved public PDF.

It completed 239 calls with 137,693 input tokens and 3,180 output tokens.

There were zero incomplete calls, provider failures, or outstanding reservations.

The new standard-rate upper bound is $0.11757975.

The cumulative bound for #49 through this run is $0.80857725 of $1, leaving $0.19142275.

Docling, pinned GLiNER, and Stanza ran as fixed specialists.

Entity linking returned no matches; coreference, nominalization, and entailment used the declared fixed substitutes.

The route, public-source digest, model, budget, and absence of review decisions were scripted controls.

The 239 OpenAI responses were real inference.

The quotation interpretation, eligibility checks, and holds were deterministic production decisions.

The source accounting, support classifications, and completeness verdicts are agent judgments.

Human UAT, adoption, and merge decisions remain outstanding.

## Verification and Limit

The focused suite passed 85 tests across quotation interpretation, Candidate inventory, selection, and composition.

The release preflight passed 66 offline tests before the paid step.

The local fast gate passed formatting, lint, Pyright, and 239 smoke tests.

The local operator-journey fixture could not enter ingestion because this workspace lacks `qpdf`; the bounded runner installed `qpdf` and passed the same release ingestion checkpoint before the live comparison.

This slice recognizes one quoted `ccomp` attached directly to one reporting predicate.

It intentionally does not extend attribution across the next three sentences.

Items 14–16 are the next measured quotation loss if the operator adopts this boundary.
