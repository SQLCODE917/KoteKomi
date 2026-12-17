# Preserve the Quoted Plan Description

- Status: Implementing; human UAT remains required
- Tracker: [Whole-Document intelligence coverage](https://github.com/SQLCODE917/KoteKomi/issues/47)
- Prior slice: [Later quoted build-upon statement](2026-12-16-continued-quoted-build-upon.md)

## Operator Outcome

The operator can review the fixed Source's description of the plan without
turning the plan into the agent of each nested action.

The Source says:

> This plan is about harnessing those strengths and working together to create real, lasting change.

KoteKomi must offer `This plan` as the exact subject, `is` as the relation,
and the complete `about ... change` phrase as the object. The adjacent quoted
block must retain Jamie Gade attribution. No Assertion is accepted without the
existing human review and write-boundary checks.

## Current Valid Behavior and Failure

The existing direct-quotation route preserves Jamie Gade and the first quoted
sentence. The existing `build upon` route preserves item 15 and carries the
same adjacent-quotation attribution when the subject value and speaker have
been reviewed. Those behaviors remain valid.

For item 14, the pinned Stanza 1.14.0 EWT parse makes `harnessing` the root,
`This plan` an `nsubj:outer`, `is` its `cop`, and `about` its `mark`. The
general route does not recognize `nsubj:outer`; it separately exposes
`those strengths` and `real, lasting change` on nested Events. The live
whole-Document result therefore loses the governing plan description and the
speaker.

## Source-to-Output Trace Before Editing

Production ownership currently runs through:

1. `parser_constituent_candidate_generation.py` builds the source-exact
   inventory and independently detects direct-quotation and `build upon`
   roles.
2. `source_grounded_selection.py` independently repeats both detections and
   has separate but equivalent exact-role selection branches.
3. `trigger_time_qualifier.py` independently repeats the prepositional
   decision before classifying remaining obliques.
4. `decontextualization_composition.py` independently repeats the quotation
   decision, consumes the repeated prepositional result, and separately
   derives continued-quotation attribution.
5. `event_review_workflow.py` consumes the selection but independently derives
   trigger arguments and continued-quotation attribution for the packet.

The owning focused regressions are
`test_quoted_reporting.py`, `test_continued_quoted_statement.py`, and the new
`test_quoted_plan_description.py`. Pipeline review/recomposition tests retain
the human-decision and write-boundary behavior.

## Boundary Contract

One Application Layer interpreter owns exact-role decisions for a review
packet. It records the rule, relation, exact subject and object roles, token
heads, source evidence, and any continued-quotation attribution in the
candidate inventory. Selection, trigger review, composition, and packet
construction consume that typed decision rather than re-running its grammar
rules.

The new `copular_about_gerund` rule requires the captured pinned shape:

- one verbal predicate head;
- exactly one `nsubj:outer` nominal subject;
- exactly one `be` copula and one `about` marker on that head;
- one contiguous, source-exact complement from `about` through the final
  non-terminal token;
- no hidden or out-of-sentence content in either role.

The relation is the exact copula, not the gerund. This preserves `This plan is
about ...` and avoids the unsupported claim that the plan itself harnesses,
works, or creates. Shapes outside this boundary remain on the general route.

Candidate inventory remains the stage that resolves this fact. Every later
stage revalidates source digests, selected ranges, accepted identities, review
bindings, and write authorization; those checks are not alternate semantic
owners.

Consumers validate the stored relation, role heads, exact source ranges, and
continued-attribution ranges against the pinned tokens and Source text. A
direct-quotation interpretation does not suppress a separately supported time
qualifier on the reporting Event.

The operator regression in `test_quoted_subject_review.py` exposed a hold after successful quoted subject review.
The packet supplied `harness` while Assertion construction looked up `be` and returned `unmapped_predicate`.
For exact arguments, the packet now exposes the stored relation label and recomposition uses that label for reviewed inputs.
The Event keeps its original trigger span.
Other packets retain their trigger label and recomposition still uses the nominal action lemma when present.

## Places That Can Disagree

Before this slice, exact quotation roles have three independent decision sites
(inventory, selection, composition), and exact prepositional roles have four
(inventory, selection, trigger arguments, composition). Continued-quotation
attribution has two downstream decision sites (review and composition). The
authoritative grammatical helpers exist, but each consumer can independently
decide whether and when to call them.

After this slice, `interpret_exact_arguments` is the one semantic owner for
all three facts. Inventory stores its typed result. Selection, trigger review,
composition, and packet construction are thin consumers. Exact-role downstream
re-derivations fall from three to zero; continued-attribution downstream
re-derivations fall from two to zero for exact-role packets. Independent source,
identity, review, transaction, and write checks remain.

## Evidence and Limits

The captured-source regression must first reproduce the current hold, then
prove the exact subject, copular relation, complete complement, and Jamie Gade
attribution. A consumer test must build the inventory, disable the grammar
owner, and prove selection and composition use the stored decision.

The focused regressions must reject altered stored evidence and preserve an
independent time qualifier without repeating the exact-role decision.

The direct-quotation and `build upon` regressions, focused Application and
Pipeline suites, fast verification, and pull-request CI must pass.

No new paid inference is authorized for this slice: the tracked #49-#53 upper
bound is $0.928425 of $1, leaving $0.071575, which is below the previous full
run's $0.11984775 bound. The last whole-Document result remains the live UAT
baseline. Offline source-exact tests do not establish a live Ledger result.
Human UAT decides support, adoption, and merge.

This slice does not resolve item 16, item 17, or accept any Assertion. It does
not generalize arbitrary copular complements or remove independent integrity
and authorization checks.
