# Recover the parties to a nominal Event

## Decision before implementation

The operator identified Anthropic and the AI Safety Institute as the parties to an agreement during the Biden administration. The topic is unknown. Participation in an evaluation is a separate statement.

On `f2aee87`, the [development capture](../packages/pipelines/tests/fixtures/ipi_promotion/README.md) includes “agreement” as an Event after QANom proposed the noun. The stored dependency tree links the subject to “reached” and the counterpart to “agreement”. The exact Candidates for both roles exist. Selection requires direct dependents and returns empty. Treating the verb as the Event instead would lose the reviewed predicate and could lose the counterpart.

Use one bounded diagnostic, one approach and at most one correction. Stop after one engineering day. Use existing Stanza and QANom results, review decisions and disposable Ledgers. Keep the ontology, ranking, model prompts and upstream trigger decisions unchanged. A nominalization score indicates a possible Event. It establishes neither a party nor a completed action.

## Operator contract

Review the Organization Anthropic at [262, 271) for Event `sge_674397629c985a79dfe04fff` in paragraph 0011. Retain the reviewed predicate “agreement”. Recompose, retry and inspect the stored proposal.

| Field | Expected Source text | Paragraph range |
|---|---|---|
| Time | In the Biden administration | [233, 260) |
| Predicate phrase | reached an agreement | [276, 296) |
| Object | with the AI Safety Institute | [297, 325) |
| Evidence | In the Biden administration, Anthropic had reached an agreement with the AI Safety Institute | [233, 325) |

Keep one pending Assertion with the original predicate phrase, including any supported modifier. No date conversion, inferred topic, new counterpart identity or automatically accepted Relationship. Keep D10's separate evidence and shared occurrence. A review of “agreement” alone cannot authorize the expanded evidence.

## Verification and stopping rule

Run the [same 20 statements](2026-12-13-shared-participation.md) in both orders. Require nine complete pending Assertions, all eight previous proposals unchanged, no new unsupported claims, wrong occurrences, duplicate proposals or accepted Assertions. Count the six deferrals and missing Event. Revert a failed or unsafe correction unless the operator explicitly accepts a separate demonstrated benefit.

Use the examples from planning as development cases only. Contrast the same noun under a supporting verb, rejection, discussion, denial, uncertainty, negation and competing attachment. Check exact subject, complete complement, predicate wording, scoped time and saved inspection. Test competing verb and noun triggers. Do not score a missing activity as a correct abstention on a positive example.

### Transfer test

Freeze the implementation before inspecting reserved sentences or results. Use an external English prose sample from the [SQuAD 1.1 training contexts](https://rajpurkar.github.io/SQuAD-explorer/dataset/train-v1.1.json), independent of the KoteKomi development capture. Keep source locations and context. Pin the dataset by SHA-256 `3527663986b8295af4f7fcdff1ba1ff3f72d07d61a20f487cb238a6ef92fd955`. This is a test of transfer beyond this implementation's examples, not a claim about the models' training data.

Select six affirmative clauses with at least three different verb and noun pairs absent from development. Count each distinct supporting verb and event noun lemma pair as one family. Prefer naturally occurring independent sentences with an explicit subject, noun and prepositional complement. Use complete clauses if full sentences are unavailable. Select by text before any model run. Pair each with one controlled contrast that changes the governing verb, polarity, modality or attribution. Mark edited controls as synthetic. Shuffle with the fixed seed `kotekomi-d09-v1` and hide pair membership and outputs during review. No replacement after viewing results.

The operator supplies the expected readings before scoring. The agent runs the pinned linguistic analyzers, records candidate omissions, tests selection and composition with the reviewed roles and compares with the parent. Count omissions in the six. Distinguish conditional composition from actual model coverage. Report failures separately for the noun candidate, role boundaries, semantic content and unsafe assertions. An unresolved reading remains unresolved. Do not claim end-to-end ingestion from a grammatical test.

Require at least three of six complete positives across at least two families and zero unsupported affirmative claims on the six controls. Freeze all twelve once. Do not tune on the answers. If only D09 passes, ask the operator whether to retain the narrow improvement. No transfer or adoption claim before review.

## Implementation and limits

The Application Layer shares the exact two-role checks introduced for D10. For a promoted nominal Event, it checks the supporting verb, subject, prepositional complement, continuity and scope. A small vocabulary restricts verbs and prepositions. No table maps individual verb and noun pairs to relationships. A complement can attach to the noun or verb. Ambiguous subjects, extra complements, modal or negated clauses and unresolved possession remain unsupported.

The existing trigger policy uses QANom upstream. Recomposition reads the stored Event and syntax without running the models again. The reviewed noun stays the predicate. The `predicate_phrase` qualifier keeps the verb, article, modifiers and noun together. An introductory named administration can qualify the agreement. A separately coordinated action remains outside the evidence. If both heads are Events, the verb yields to its nominal Event in either order. A verb without a corresponding nominal Event retains its original path.

## Development checks

The implementation agent replayed the operator's [previously reconstructed choices](2026-12-13-shared-participation.md). The original export contained 24 of 38 paired responses. Saved review packets and earlier answers supplied the rest. The replay used disposable Ledgers and cached validated paragraph inputs. The captured regression independently exercises normal input loading.

The same 20 statements from three paragraphs of one document produced eight complete pending Assertions on the parent and nine after this change, in both orders. Only D09 changed. Its subject occurrence matches D10. The other eight proposals retained their identifiers, qualifiers and evidence. Four statements stayed held, six deferred and one lacked an Event. No new unsupported or accepted Assertion appeared. In a separate upgrade check, a review of only [287, 296) failed the evidence check when applied to the longer statement.

A separate development probe used the pinned Stanza and QANom Adapters on 17 sentences from planning. The agent tested the selected noun with a temporary subject reference to isolate grammatical composition. This omits live Event routing, external grounding and identity review. Every target noun passed the candidate filter, even under rejection and denial.

| Examples | Parent propositions | Candidate propositions |
|---|---:|---:|
| Three variations of reaching an agreement | 0/3 | 3/3 |
| Contribution, investigation, warning, decision, visit and complaint | 0/6 | 5/6 |
| Eight negative or misleading controls | 0/8 | 0/8 |

The candidate retained “reached a provisional agreement” and “In April” in their respective examples. The warning to “its suppliers” remained unresolved because possession was ambiguous. These examples informed development and cannot establish independent transfer.
