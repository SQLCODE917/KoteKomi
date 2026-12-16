# Johnson County release compared with the Ledger

Compare the [original page](../packages/adapters/tests/fixtures/pdf/2025-community-health-improvement-plan-press-release.pdf) with the Ledger at `c2195019eebae6d782aa3bf239e377bc08b63222`.
The [fixed agent reading](https://github.com/SQLCODE917/KoteKomi/issues/47) predates this comparison.
On December 16, 2026 the agent checked the rendered page, text and six link destinations before scoring.
The file matches SHA-256 `510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7`.
This development case already appears in operator journey tests.
The agent knew their selected clause.
The comparison leaves prior human readings unchanged and awaits operator UAT.

## Page 1 in reading order

The Pipeline planned 15 paragraphs from 19 saved text regions.
They touch 11 of 15 original units, including the end marker and part of unit 04.
Four units received no analysis.
Counting just the informative units gives 10 of 14 touched.
A touch means some text reached analysis, even if the paragraph ended with gaps.
It gives no credit for intelligence.
Numbers in the middle column identify the saved DocumentNode suffixes.
The final column uses the fixed item numbers.

| Unit and Source evidence | Saved text and route | Expected meaning and first observed loss |
|---|---|---|
| 01 · Motto | 0001 furniture | 01. Paragraph selection skips the aspiration of optimal health for all. |
| 02 · Agency logo and decorative rule | No text node | 02. The representation lacks the issuing agency on the letterhead. Body mentions cannot replace that evidence. |
| 03 · Director line | 0002 | 03. Danielle Pettit-Majewski is director. Mention interpretation fails on her name. |
| 04 · Release block, left and centre | 0003 heading, 0004 | 04. Selection skips PRESS RELEASE. Immediate release and March 18, 2025 reach analysis. The mention answer fails validation and no release metadata survives as intelligence. No adoption date follows. |
| 05 · Contact block, right | 0005–0010 | 05–06. Layout separates Contact, Jamie Gade, Social Determinants of Health, Coordinator, Phone and 319-688-5865 into six paragraphs. See 09 for a second chance at 05. |
| 06 · Title | 0011 heading | 07. Selection skips the explicit announcement. Count it once with 07 below. |
| 07 · Iowa City dateline and lead | 0012 | 07. HealthyJoCo shares the Community Health Improvement Plan. The name fails interpretation and the share packet lacks both roles. 08. CHIP abbreviates the community strategy built on county strengths and assets. No interpreted plan identity or abbreviation survives. 09. The mission to evaluate, promote and improve health guides collective action. The packet for provides retains the roadmap but separates the mission verbs. |
| 08 · Priorities | 0013 | 10. Docling joins “prioritieshealthcare”, damaging the first boundary of healthcare access, mental health, housing and food security. 11. The assessment identified these through community input and data collection. 12. HealthyJoCo envisions resources, access and opportunities for all in a resilient, safe and inclusive community. The remaining Event proposals lack participants. The identified packet omits the assessment and the reflect object ends at “diverse community”. |
| 09 · Quotation | 0014 | 05, 13–16. Gade, the coordinator, describes people, organizations and solutions, using those strengths together for lasting change, ongoing work and prospective collaboration with new and existing partners. No eligible speaker survives. The said packet has neither speaker nor quotation. The build packet reduces its subject to “Many”. No agreement follows. |
| 10 · Invitation | 0015 | 17. HealthyJoCo invites everyone to explore CHIP and get involved. The packet retains subject and audience but lacks an eligible identity and splits the invited actions. 18. The plan link survives as printed text without its destination metadata. Availability concerns publication time. |
| 11 · Partnership and contact | 0016 | 19–21. Johnson County Public Health leads HealthyJoCo. Staff and community leaders work toward county well-being. Leave “They” unresolved in the commitment to a healthier, more connected community. Mention failures precede review. The led packet has neither leader nor effort. No standing relation survives. 22. Subscription and email invitations retain printed addresses but lose link metadata. |
| 12 · End marker | 0018 | No expected item. Analysis processes ### after the footer links. |
| 13 · Learn more | 0017 | 23. The representation drops the agency link destination and joins the two footer invitations. |
| 14 · Social channels | 0017 | 24. Facebook and Instagram remain visible without account destinations. Follow retains only “us” as object. |
| 15 · Address and numbers | 0019 furniture | 25. Selection skips 855 S. Dubuque Street, Suite 113, Iowa City, IA 52240, general phone 319-356-6040 and fax 319-356-6044. |

The original targets are [plan](http://www.healthyjoco.com/), [newsletter](https://healthyjoco.substack.com/), [team](mailto:healthyjoco@johnsoncountyiowa.gov), [agency](http://www.johnson-county.com/health), [Facebook](http://www.facebook.com/jciowaph) and [Instagram](https://www.instagram.com/jciowaph/).
The saved representation lists no Document references.
Loss of a link target alone cannot explain missing statements where printed text suffices.

## Local inference

The agent found **0/25 complete items** and no partial, unsupported or duplicate Assertions.
There were no Assertion proposals, accepted Assertions or retrievable statements.
The 25 expected items remain missing at statement level.
Yield was 0/15 units and 0/14 informative units.
No review decision was possible from the available candidates.

All 15 paragraphs executed with gaps.
Of 39 mention candidates, none received a valid interpretation.
All 33 interpretation calls failed validation.
Two failed interpretations were reused.
Four other candidates had no interpretation attempt.
The model often echoed a name instead of classifying its role.
Both boundary adjudications failed and a separate noun judgment for “community” in 0016 failed.
No standing fact reached a decision.

The Ledger held 41 pending Event proposals with distinct head EvidenceTargets, no participants and no duplicate spans.
Qwen classified every tested verb as a helper and rejected every tested noun.
The Pipeline retained all 41 verbs under `uncorroborated_model_helper`.
It does not discard a verb solely on that answer.
The following agent judgments concern proposed Events only.

| Judgment | Unit and exact head words |
|---|---|
| 4 supported but incomplete event mentions | 07 share, 08 identified, 09 said, 10 invites |
| 6 unsupported as separate happenings | 05 Contact is a label. 07 live, work, learn and play describe the population. 09 existing modifies partners. |
| 8 held for scope in 07–08 | 07 designed, build, Guided, evaluate, promote, improve, provides. 08 highlights. |
| 3 held for vision or state in 08 | reflect, have, thrive |
| 7 held for attribution or scope in 09 | harnessing, working, create, build, step, collaborate, improve |
| 4 held under the invitation in 10 | explore, discover, get, shaping |
| 7 held for leadership, purpose or invitation in 11 | led, bringing, strengthen, fostering, staying, subscribe, contact |
| 2 footer invitations in 13–14 | Learn, Follow |

The 31 uncertain cases require their surrounding purpose, state or invitation before interpretation.
A request to subscribe gives no evidence that someone subscribed.
All 41 saved composition outcomes lack reviewed Assertion inputs.
Reopening review packets gives 27 missing-input holds, 13 time or place holds and one unsupported object complement for “discover”.
None offers an eligible identity.
The first recorded problem in a paragraph need not explain every later omission.

Two attempts stopped during the quotation under memory pressure.
The completed run used the first 88 local answers again only for identical schemas and input digests.
The remaining 85 answers came from fresh local inference.

The agent ran `run_ingestion_workflow` on the entire PDF in a disposable Ledger and Archive.
The configured LM Studio endpoint was unavailable.
A temporary test runtime used local Transformers with Qwen2.5-0.5B-Instruct at `7ae557604adf67be50417f59c2c2f167def9a775`.
It applied the tokenizer chat template to each task as one user message, with greedy CPU inference capped at 128 new tokens or the lower task limit.
Docling, pinned Stanza English and GLiNER ran locally.
Test doubles returned no knowledge base matches or coreference clusters, treated nouns as possible nominalizations and supplied high entailment when requested.
Those substitutions limit conclusions about identity, attribution and Event selection.
The results measure this combination only.
They cannot estimate the default 14B model's performance.

## Scripted review control

The same PDF went through the existing [operator journey](../packages/pipelines/tests/test_operator_journey.py) in a separate disposable Ledger.
All 15 paragraph receipts completed with scripted external answers.
The fixture supplies the grammar, HealthyJoCo match and model choices for the opening.
One Event reached review with `assertion_inputs_unavailable`.
No Assertion existed before review.

The script chose HealthyJoCo as a new Organization, “shared” as predicate and secondary authority.
It produced one pending Assertion with actual modality and the literal object “Plan”.
The EvidenceTarget reads “HealthyJoCo is excited to share the Community Health Improvement Plan” at 0012, characters `[49,118)`.
The subject survives, but `[114,118)` names only the final word.
The fixture also assigns secondary authority to the agency's own release.
The title supports an announcement, but the opening alone expresses enthusiasm to share.
The agent counted one incomplete proposal for 07, zero complete items, zero separate unsupported claims and zero duplicates.
The pending Event and Assertion describe the same occurrence.
No statement received approval.
HealthyJoCo resolved to an identity with no Assertion hit.
The other three names had no graph match.
This control contributes no automatic recovery.

## Participant access

Before scoring, the agent selected direct person and organization associations, including metadata.
Exclude platforms used as channels and the ambiguous “They”.
Require the correct statement and its evidence from each name.

| Starting name | Expected items | Reached |
|---|---|---|
| Johnson County Public Health | 02, 03, 06, 07, 19, 23, 24, 25 | 0/8 |
| Danielle Pettit-Majewski | 03 | 0/1 |
| Jamie Gade | 05, 06, 13–16 | 0/6 |
| HealthyJoCo | 07, 09, 12, 17, 19, 20, 22 | 0/7 |

Both runs reached 0/22 expected pairs with matching evidence.
Retrieval conditional on accepted statements is inapplicable.
The local run had four missing seeds.
The scripted review also left a pending HealthyJoCo Organization under a different ID from the newly created identity.
That is one potential identity duplicate and zero duplicate accepted statements.

## Repeat the comparison

Run the routing check and scripted control from the repository root.

```bash
uv run pytest packages/pipelines/tests/test_user_ingestion_run.py::test_user_ingest_checkpoints_and_reuses_the_complete_hybrid_document packages/pipelines/tests/test_operator_journey.py::test_recomposition_proposes_assertion_and_replay_shows_it
```

The routing check matches the saved regions to the fixed page and compares replay text with the stored spans.
A changed route calls for another page comparison.
These tests do not run Qwen.
For a new inference run, use a fresh disposable Ledger, the same PDF and the fixed reading.
Reopen the run with `load_paragraph_inputs` using its IngestionRun ID.
Compare the saved paragraph stages, proposals and exact evidence before and after any review.
Query each name with `kotekomi retrieval query-graph` and check the same current Assertion and evidence.
Keep any changed runtime separate.

## Next comparison

Trace the failed interpretation of HealthyJoCo in 0015 and Jamie Gade in 0014.
Both names appear as exact candidates.
The invitation already has a subject and audience, yet review cannot select HealthyJoCo.
Check valid, invalid and ambiguous answers through the existing interpretation and eligibility checks.
Keep malformed answers held and compare the resulting review packets against this page.
This precedes changing graph traversal because no Assertion reached it.
Retain the title, layout, quotation scope and spurious Event cases for reassessment.
A change to mention handling alone cannot establish recovery of the full statements.

## Bounded OpenAI comparison

Use the same release, fixed reading, Docling, pinned GLiNER and Stanza and four specialist
controls described above. Change the LLM to the OpenAI profile with GPT-5.4 mini
(`gpt-5.4-mini-2026-03-17`). Use a disposable Ledger and no review decisions. Check whether
interpretation failures persist and whether the original 25 items become usable. Compare
every paragraph, pending changes and name query before choosing the next intervention.

The [experiment workflow](../.github/workflows/ledger-experiment.yml) checks routing and
installs specialists without a key. Only the final step receives the repository secret.
The [runner](../scripts/evaluate_release.py) verifies the public PDF digest and the two
real installations, then binds the four substitutes for this comparison only.
Operator defaults and review requirements stay unchanged.

Reserve the configured input window and maximum answer before each serial generation.
Settle from provider usage at the [standard rates](https://developers.openai.com/api/docs/models/gpt-5.4-mini)
of $0.75 and $4.50 per million input and output tokens, counting cached inputs at full
price. An interrupted generation keeps its reservation. Stop on a provider error or if
the next reservation would exceed $1. The limit covers this experiment including retries.
Set PRIOR_COST_UNITS to all earlier reservations and settled costs in hundredths of a microdollar.
A new process deducts this amount before admission. Never restart with a fresh allowance.
Check the Actions log first. If prior spend cannot be bounded, hold the run.

For later #47 experiments, verify rates and prior runs before selecting a new authorized
branch and exact previous commit in the workflow. Keep the pinned model and a single
budget for the entire experiment. Use only approved public inputs. Report any unavailable
runtime instead of substituting another model. Keep simulated answers out of live scores.
