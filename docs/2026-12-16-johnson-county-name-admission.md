# Hold titles and addresses before identity proposal

The [Johnson County release](../packages/adapters/tests/fixtures/pdf/2025-community-health-improvement-plan-press-release.pdf) is the fixed one-page development source for [Ledger 47](https://github.com/SQLCODE917/KoteKomi/issues/47).
This comparison preserves the operator's earlier readings and decisions.
The new production boundary holds interpreted identity spans when they are embedded in a web or email address, when a bare person title follows a person appositively, or when a proposed person span contains a shorter exact person followed by a comma suffix.
It changes no review or accepted record.

The tables below describe the initial run only. See [PR #51](https://github.com/SQLCODE917/KoteKomi/pull/51) for the latest whole-page comparison and UAT decision, and [#47](https://github.com/SQLCODE917/KoteKomi/issues/47) for cumulative costs.

## Initial measurement at c0f1026

The [bounded run](https://github.com/SQLCODE917/KoteKomi/actions/runs/49852372849/job/153614852103) exercised revision `c0f1026` before the combined-span check was added.
It preserved HealthyJoCo as the selectable subject for “invites” and kept the lowercase URL and email fragments out of Organization proposals.
It did not preserve the plan as a selectable subject for “provides”.
It proposed both `Jamie Gade` and `Jamie Gade, Social Determinants of Health Coordinator` as Actors.
The live package target of one Jamie Gade was therefore missed.

The combined proposal exposed a boundary shape absent from the first tests: the model supplied the whole name-and-title span as a person rather than a separate title span.
The follow-up patch deterministically holds that exact logged shape when the shorter exact person is also present.
Replaying the same four logged interpretations from paragraph 0014, segment s1, against both versions changed one name decision.
Both kept the short name. Only the corrected version held the longer span as `composite_person_span`.
This isolates the decision even when fresh model outputs differ.

The missing plan choice arose earlier.
In [#50's constrained arm](https://github.com/SQLCODE917/KoteKomi/actions/runs/49826458378/job/153522659733), paragraph 0012 had an eligible `HealthyJoCo's CHIP`.
The initial #51 review packet still had that grammatical subject, but grounding offered the two parts separately and rejected a longer span containing Johnson County.
[Review](../packages/pipelines/src/kotekomi_pipelines/event_review_workflow.py) checks exact subject ranges against [eligible occurrences](../packages/application/src/kotekomi_application/identity_occurrence_acceptance.py).
The [identity proposal check](../packages/application/src/kotekomi_application/hybrid_proposed_changes.py) does not generate those occurrences.
A different choice on a fresh run alone cannot establish that this check caused the difference.

## Source versus Ledger

The run routed the same 15 paragraphs and touched 11/15 fixed source units, including part of the release block.
It touched 10/14 informative units and yielded complete intelligence in 0/15 units and 0/14 informative units.
There were no Assertion proposals, accepted Assertions or retrievable statements.
All 25 fixed items remain missing at statement level, with no partial, unsupported or duplicate Assertions.

| Unit · items | Live Ledger result |
|---|---|
| 01–02 · 01–02 | The motto is skipped. The logo has no text node. Johnson County Public Health appears later, without the letterhead statement. |
| 03–04 · 03–04 | Danielle Pettit-Majewski is eligible, but the director relation is held. The release label is skipped and the date is unclear. |
| 05 · 05–06 | The contact occurrence of Jamie Gade survives. The title and contact phone remain unconnected. |
| 06–07 · 07–09 | The title is skipped. “share” has no subject or object. “provides” has `HealthyJoCo's CHIP` and the roadmap text, but no selectable subject. The mission remains absent. |
| 08 · 10–12 | The four priorities, assessment method and shared vision produce no complete statement. |
| 09 · 05, 13–16 | Jamie Gade and a combined name-and-title span both become Actors. “said” has no speaker or quotation. The four reported meanings remain absent. |
| 10 · 17–18 | HealthyJoCo is selectable for “invites” with all community members as object. Exploration, participation and plan availability remain incomplete. The lowercase URL fragment is held. |
| 11 · 19–22 | HealthyJoCo and Johnson County Public Health survive as Organizations. “led” has neither argument, and no leadership, purpose, commitment or contact invitation is complete. The email domain is held. |
| 12 | The end marker reaches analysis. No intelligence is expected. |
| 13–14 · 23–24 | The agency and Instagram survive as Organizations, but neither information-link nor follow statement is complete. Instagram is unsupported as a separate institution by this text. |
| 15 · 25 | Selection skips the postal address, general phone and fax. |

The 40 Event proposals occupy distinct head positions.
The preserved agent reading classifies four as supported but incomplete (`share`, `identified`, `said`, `invites`), five as unsupported separate happenings and 31 as held for surrounding purpose, state, attribution or invitation scope.
Review packets hold 26 Events for missing inputs, 13 for time or place and one for the complement of `discover`.
The live run proposed two Actors and four Organizations.
The exact Jamie Gade, HealthyJoCo and Johnson County Public Health have direct name evidence.
The combined Actor duplicates Gade; `Public health` does not establish a separate organization here; and Instagram does not establish a separate institution.
These are agent judgments, not operator decisions.

Expected participant access with matching statement evidence remains 0/8 for Johnson County Public Health, 0/1 for Danielle Pettit-Majewski, 0/6 for Jamie Gade and 0/7 for HealthyJoCo: 0/22 overall.
All four graph queries report a missing seed.
Conditional access is inapplicable because there is no accepted statement.

## Initial run and cost evidence

GPT-5.4 mini (`gpt-5.4-mini-2026-03-17`) completed 244 calls with 146,719 input and 3,476 output tokens.
Every call reconciled to a saved outcome; there were zero incomplete calls, no provider failure and zero outstanding reservation.
The new standard-rate upper bound is $0.12568125.
The cumulative bound for #49, #50 and this attempt is $0.45916275 of $1.

The run saved 55 mention candidates, 50 interpretations and 34 eligible occurrences.
All 48 fresh interpretation calls parsed and mapped; two answers were reused for identical inputs.
Eight of 15 paragraphs completed without a stage gap, and one Event had a selectable subject.
The three address-related occurrences remained visible in interpretation and grounding evidence rather than being erased.

Docling, pinned GLiNER and Stanza ran for real.
Entity linking returned no matches; coreference, nominalization and entailment used the fixed specialist substitutes.
The workflow route, digest, model, budget and absence of review decisions were scripted controls.
The 244 OpenAI responses were real inference.
The source accounting, support classifications and target verdict are agent judgments.
Earlier human readings remain unchanged; a human has not supplied UAT, adoption or merge decisions for this slice.

## Verification and limit

Focused tests cover exact names, separate appositive roles, the live combined name-and-title shape, two comma-separated participants, standalone HealthyJoCo, URL/email/domain fragments and write-boundary source validation.
The proposal integration test keeps one exact Jamie Gade when a separate title is present.
Ruff and focused Pyright pass.
After restoring the locked dependencies, the local fast gate passed 239 tests.

The [first correction run](https://github.com/SQLCODE917/KoteKomi/actions/runs/49882766937/job/153722546374) stopped on HTTP 503 after 172 completed calls (104,017 input and 2,277 output tokens).
The runner retained $0.021504 for the interrupted request. The attempt adds at most $0.10976325, bringing the cumulative bound to $0.568926.
Exclude this incomplete attempt from quality scoring and deduct its full bound before retrying.

Adoption requires a completed whole-Document run demonstrating one Jamie Gade while preserving the `invites` and `provides` choices, malformed-answer holds and the address exclusions.
The next intelligence loss after that boundary is the missing speaker and quotation for `said`; identity proposals alone cannot recover items 13–16.
