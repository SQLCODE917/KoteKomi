# Preserve the Quoted Collaboration Statement

- Status: Implementing; human UAT remains required
- Tracker: [Whole-Document intelligence coverage](https://github.com/SQLCODE917/KoteKomi/issues/47)
- Prior slice: [Quoted plan description](2026-12-17-quoted-plan-description.md)

## Operator Outcome

The operator can review the fixed Source's complete description of public
health's intended collaboration without promoting its nested actions to
separate complete claims.

The Source says:

> Public health is excited to step into these areas to collaborate with new and existing partners to improve health across Johnson County.

KoteKomi must offer `Public health` as the exact subject, `is` as the
relation, and the complete `excited ... Johnson County` phrase as the object.
The adjacent quoted block must retain Jamie Gade attribution. The nested
`collaborate` and `improve` Events remain held unless they independently meet
the existing composition contract. No Assertion is accepted without the
existing human review and write-boundary checks.

## Current Valid Behavior and New Failure Case

The existing exact-argument interpreter preserves the direct quotation, the
later `build upon` statement, and the quoted plan description. It stores one
typed semantic decision in the candidate inventory for later stages to
consume. Those behaviors remain valid.

For this sentence, the pinned Stanza parse makes `excited` the adjectival
root, `Public health` its nominal subject, `is` its copula, and `step` its
open clausal complement. `collaborate` and `improve` are nested adverbial
clauses. The current whole-Document result splits the sentence into held
`step`, `collaborate`, and `improve` Events, recovers no complete statement,
and loses the quoted Jamie Gade attribution.

## Source-to-Output Trace Before Editing

Production ownership before this slice is:

1. `hybrid_event_triggers.py` and `hybrid_event_semantics.py` retain HP-4
   trigger evidence and HP-6 source-grounded Events.
2. `ingestion_inspection.py` independently joins HP-6 Events to HP-4
   triggers and paragraph coordinates for inspection.
3. `event_review_workflow.py`, `ingestion_composition_pass.py`, and
   `ingestion_composition_inspection.py` each rebuild that inspection profile
   to rediscover the same Event input.
4. `parser_constituent_candidate_generation.py` calls the one exact-argument
   interpreter and stores its result in the candidate inventory.
5. selection, review, composition, and proposal construction consume the
   stored exact roles while preserving independent source, identity, review,
   transaction, and write checks.

The behavior is owned by
`test_quoted_collaboration_statement.py` and the operator path in
`test_quoted_subject_review.py`. The shared R20 input mapping is exercised
with the existing real HP-4/HP-6 fixture in `test_replay_reader.py` and by the
Pipeline verification suite.

## Bounded Grammar Contract

The new `copular_excited_xcomp` exact-role rule requires the captured shape:

- the selected Event head is a verbal `xcomp` of the sentence-root adjective
  `excited`;
- the adjective has exactly one nominal subject, one `be` copula, and this one
  open complement;
- the Event head has exactly one direct `to` marker;
- the subject and complement are contiguous and source exact; and
- every included dependent has an allowlisted relation from the captured
  parse.

The typed result records the exact copula, complete subject and complement,
token heads, source ranges, and continued-quotation attribution. An altered
adjective does not enter the rule. Nested `collaborate` and `improve` Events
do not reuse the whole-sentence interpretation.

## Paired R20 Refactor

This slice pairs the functional change with the next unchecked R20 queue
item. `ingestion_event_inputs.py` becomes the Application Layer owner of the
pure HP-6 Event to HP-4 trigger join and paragraph coordinate binding.
`ingestion_run_inputs.py` becomes the Pipeline owner of explicit-run coverage,
Archive, and paragraph loading. Replay keeps only its latest-run user choice
and delegates the validated load.

Review, composition, inspection, and annotation profiles consume the same
typed `IngestionEventInput`. It carries Event identity, source-segment and
source-text provenance, paragraph-local trigger and head ranges, TextView
binding, and node offset. The boundary validates parent Preview identity,
source evidence, representation, node, TextView, and paragraph text before a
consumer can use it.

The next same-kind R20 change belongs in `ingestion_event_inputs.py` for
Event/trigger/coordinate semantics or `ingestion_run_inputs.py` for explicit
IngestionRun loading. Stage consumers should remain thin.

## Places That Can Disagree

Before the refactor, the fact “this retained Event has this paragraph-local
trigger, head, and TextView” has three independent production consumers:
inspection profile construction, composition, and review. Its authoritative
evidence is split between HP-4, HP-6, and the representation bundle, while
each consumer can choose a different join path. Three downstream sites also
re-derive the mapping through the inspection profile.

After the refactor, `ingestion_event_inputs` is the one semantic owner:
**3 → 1 independent decision sites** and **3 → 0 downstream re-derivations**.
Inspection remains one consumer of the typed result, not another owner.
Explicit-run coverage and Archive loading likewise move from replay transport
to one neutral Pipeline boundary. Independent integrity, accepted-identity,
review, transaction, and write-authorization checks remain unchanged.

The exact-role fact already has one owner, `interpret_exact_arguments`; this
slice adds one bounded rule there and no downstream decision site.

## Evidence and Limits

The fixed public sentence was parsed in bounded GitHub Actions run
`50123219757` with the repository's pinned Stanza specialist. It made no
OpenAI call and exposed the captured dependency shape above.

The focused regressions must prove the complete source-exact statement,
targeted Jamie Gade attribution after the existing reviews, no accepted
Assertion, a near-miss hold, and no duplicate whole statement on the nested
Event. The real HP-4/HP-6 fixture must prove the typed Event input reaches its
consumer with exact trigger and TextView evidence. Focused tests, fast
verification, and full pull-request CI must pass.

No new paid inference is authorized for this slice. The tracked #49–#53
upper bound remains $0.928425 of $1, leaving $0.071575. The prior live
whole-Document result remains the comparison baseline. Offline source-exact
tests and the fixed Stanza parse do not establish a live Ledger result.
Human UAT decides support, adoption, and merge.

This slice does not resolve later source items, accept an Assertion, or
generalize arbitrary adjective complements.
