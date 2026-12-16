# Which names can a reviewer select?

The [Johnson County release](../packages/adapters/tests/fixtures/pdf/2025-community-health-improvement-plan-press-release.pdf) names Jamie Gade as the coordinator and speaker.
The revised instructions led to two supported subject choices and a false second person for Gade's job title.
The agent recommends keeping these instructions in the experiment only.
The target of more useful choices without new false identities was missed.
The operator accepted the [#49 baseline](2026-12-16-johnson-county-baseline.md#gpt-54-mini-results).
That decision and the [fixed reading](https://github.com/SQLCODE917/KoteKomi/issues/47) stand.
The comparisons below are agent judgments on a known development page.

## Source and Ledger for UAT

Compare the complete page with the [inventory and link targets](2026-12-16-johnson-county-baseline.md#page-1-in-reading-order).
The rows below cover every unit, including material outside the five body paragraphs.
Neither arm proposed, accepted or retrieved an Assertion.
All 25 expected items remain missing, with zero partial, unsupported or duplicate Assertions.
Both examined 11/15 units including part of 04, touched 10/14 informative units and yielded complete intelligence in 0/15 and 0/14 respectively.

| Unit · items | What reached review with the revised instructions |
|---|---|
| 01–02 · 01–02 | Selection skips the motto. No text node for the agency logo. |
| 03–04 · 03–04 | The director's name survives. Overlap and source order hold the relation. The release heading is skipped and the date is unclear, previously a publication in the control. |
| 05 · 05–06 | Gade survives as a person. The separate role and telephone lines remain unconnected. |
| 06–07 · 07–09 | The title is skipped. “share” still has no subject or object. “HealthyJoCo's CHIP” is selectable for “provides” with a roadmap as object, without the mission. Count one announcement across both regions. |
| 08 · 10–12 | “prioritieshealthcare” remains joined. The four priorities, assessment method and shared vision lack complete statements. |
| 09 · 05, 13–16 | Gade is eligible, but “said” has no speaker or quotation in its review packet. The remarks about strengths, change, ongoing work and possible collaboration remain absent. The title becomes a second Actor. |
| 10 · 17–18 | HealthyJoCo is selectable for “invites” with “all community members” as object. Exploring the plan and ways to participate remain separate. The URL supplies no availability statement. |
| 11 · 19–22 | Both names survive. “led” lacks both arguments. No leadership, purpose, commitment or contact invitation is complete. Keep “They” unresolved. |
| 12 | The end marker reached analysis. No item expected. |
| 13–14 · 23–24 | Agency and channels survive as names. Account and information links remain missing. |
| 15 · 25 | Selection skips the address, general phone and fax. |

The original instructions offered zero selectable subjects.
Both revised choices still require review and missing Assertion inputs.
Both arms held 26 Events for inputs, 13 for time or place and one for the complement of “discover”.
Nine revised standing relation decisions and six control decisions were held.
No scripted review, identity acceptance or human quality judgment entered either run.
All four name queries lacked a seed.
[Expected statement and evidence pairs](2026-12-16-johnson-county-baseline.md#participant-access) reached 0/8 for the agency, 0/1 for the director, 0/6 for Gade and 0/7 for HealthyJoCo.
Conditional access is inapplicable.

Each arm proposed 40 Events at 40 distinct head positions.
Apply the [original head judgments](2026-12-16-johnson-county-baseline.md#local-inference) with “have” present in both.
The control omitted “existing” and the revision omitted the contact label “Contact”.
Each therefore has four supported incomplete mentions (share, identified, said, invites), five unsupported as distinct happenings and 31 held for context.
The counts conceal different errors.

The control proposed three Organizations, HealthyJoCo, Facebook and Instagram.
The revision also proposed Johnson County Public Health and two Actors.
The agency and Gade have direct support. HealthyJoCo names the collaborative effort, with its organizational status open.
The two social channels do not establish separate institutions in this passage.
The extra Actor “Social Determinants of Health Coordinator” duplicates Gade's referent and has no support as a distinct person.
Among eligible occurrences, “IOWA” and “CITY” split a single place, “johnsoncountyiowa.gov” became a place and three address fragments became organizations.
These six suspect spans produced no separate additional records.
Eligibility alone cannot establish a valid identity.

## Reproducing the comparison

[Live job at adcfdd5](https://github.com/SQLCODE917/KoteKomi/actions/runs/49826458378/job/153522659733) used the same digest-locked public PDF and separate disposable Ledgers.
The control restored #49 task rendering before the revised run.
Only the experiment script now adds the five-line answer guidance.
The agent checked all seven logged Gade and HealthyJoCo input pairs byte for byte against that suffix.
The original task input was identical in each pair before the appended instructions.
Other model calls were fresh, so this comparison cannot isolate every downstream difference or reconstruct individual #49 errors.

| Measurement | #49 | Fresh control | Revised |
|---|---:|---:|---:|
| Paragraphs without gaps | 3/15 | 5/15 | 9/15 |
| Parser successes | 7/44 | 9/47 | 46/46 |
| Saved interpretations including reuse | 4/50 | 8/52 | 48/52 |
| Eligible occurrences | 4 | 6 | 32 |
| Selectable subjects | 0 | 0 | 2 |

All 38 fresh control parse failures had the wrong line count.
One parsed answer for “Social Determinants of Health” referenced unknown support.
No parsed answer failed candidate mapping.
The revision had neither mapping failure, two reused interpretations and four gaps from “its”, “They”, one unresolved boundary and one unselected boundary.
The following ModelRun prefixes locate exact public inputs and diagnostics in the job log.

| Occurrence | Control | Revised |
|---|---|---|
| Contact Gade | mrn_ee3d4e · person | mrn_c27f8d · person |
| Quoted Gade | mrn_ca85c4 · line count | mrn_aa0974 · person, actor |
| Inviting HealthyJoCo | mrn_5e46ca · line count | mrn_24e188 · organization, actor |

GPT-5.4 mini (`gpt-5.4-mini-2026-03-17`) completed 232 control and 243 revised generations.
All 475 reconcile to saved outcomes with 270,760 input and 6,158 output tokens, zero incomplete calls and zero outstanding reservations.
The standard-rate upper bound was $0.230781, or $0.3334815 including #49 against $1.
Docling, GLiNER and Stanza ran for real.
Entity linking returned no matches and coreference, nominalization and entailment used the fixed specialist substitutes.
No external identity validation occurred.

Next, distinguish names from adjacent roles and address fragments before allowing identity proposals.
Retain the two supported choices and check the entire page again before adoption.
Retrieval cannot recover statements that never reached review.
