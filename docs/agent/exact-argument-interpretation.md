# Exact argument interpretation

Use the Application Layer exact-argument interpreter when pinned linguistic
evidence supports one complete subject, relation, and object more precisely
than the general source-grounded selector.

`exact_argument_interpretation.py` is the semantic owner. Candidate inventory
stores its typed decision, including exact Source ranges, token heads,
provenance-bearing attribution, and the rule identity. Selection, review, and
composition consume that decision. They must validate source and token
bindings, but must not independently re-run its grammatical choice.

## Current bounded rules

- `quoted_reporting` preserves one direct quoted statement and its speaker.
- A quoted complement governed by the same trigger requires coverage by the exact object.
  If the current roles omit it, review and Composition hold the Event.
- `prepositional_predicate` preserves the declared `build upon` shape and any
  independently supported continued-quotation attribution.
- `copular_about_gerund` preserves the plan's complete `is about ...` value.
- `copular_excited_xcomp` preserves the complete quoted `is excited to ...`
  value without promoting nested activities to complete statements.
- `community_invitation` preserves HealthyJoCo's complete invitation audience
  and participation actions. Nested activities do not inherit the whole
  statement.

Add a rule only from captured, approved Source evidence. Require the narrow
dependency shape, source-exact contiguous ranges, and explicit negative or
near-miss coverage. Keep unsupported shapes on the general held route.

The ordinary direct Event admission also supports a bounded realized governing
threat whose infinitival content stays prospective. It consumes the existing
clause-content and temporal owners; the governing subject, possessive and
counterpart must each have one retained specialist-validated HP-2 antecedent
with exact source and corroborated named occurrence evidence. The source literal
and the reference-resolved CompleteProposition remain distinct and replayable.
Qualification and independent NLI receive the same pinned source interval
(including referenced earlier sentences). HP-7/HP-9 carry that proposition
into a pending Assertion, never into an accepted or completed inner action.
Missing, ambiguous, foreign, uncorroborated or differently attached evidence
keeps this path unavailable without changing the ordinary review route.

HP-2 can retain a specialist's exact prior nominal span without inventing a
MentionCandidate or entity identity: the selected multiword target must be the
exact suffix of its unique definite-article cluster member, and the prior
determiner-bound phrase must share its lexical head. The existing bounded
semantic validation decides that reference. Ambiguous or declined evidence
holds rather than substituting an unrelated catalog item; HP-3 still does not
ground an anaphoric source span as an independent entity.

The HP-10 source-owned standing relation path also binds exact Actor title
descriptions. Its specialized owner `standing_fact_actor_role.py` distinguishes
a definite, comma-bounded nominal apposition after the proper name and an
exact attached title before the proper name (including a parser-owned
possessive marker outside that name). The role is a source-reported literal
description, not an Employer relationship, an accepted Actor, or an inferred
literal predicate. These roles use the same typed complete proposition,
qualification, independent NLI, and pending HP-9 replay as the existing
implicit Organization classification; order and exact role proof must match
the distinct relation type. Unsupported or reported/quoted attachment holds.

A specialist-validated non-entity HP-2 reference can also support an exact
literal source status. `standing_fact_literal_status.py` owns only the narrow
unmodalized, unquoted negated copular construction. HP-10 carries the original
reference decision, antecedent span and exact HP-4 token ranges into its existing
complete-proposition qualification and HP-9 replay. It preserves the literal
subject, negation and status; no separate entity, predicate guess or proposal
execution is introduced. Unresolved or differently scoped references hold.

## Change and verification path

Put the next same-kind semantic rule in
`packages/application/src/kotekomi_application/exact_argument_interpretation.py`.
Keep its captured regression beside the owning Application tests. When the
operator-visible packet or pending proposal changes, exercise the real review
and recomposition path in `packages/pipelines/tests/` as well.

Preserve independent digest, evidence, accepted-identity, review, transaction,
and write-authorization checks. Those checks validate a stored decision; they
are not alternate semantic owners. No exact-role rule accepts an Assertion.

Run the focused exact-argument, selection, composition, and operator-review
tests listed in [the check plan](../CHECK_PLAN.md), then the ordinary fast and
pull-request gates. Tests establish implementation behavior; Source-versus-
Ledger assessment and human UAT remain separate.

## Historical implementation evidence

The current contract above replaces the slice-local implementation notes.
Their exact revisions remain available in Git:

- [direct quoted statement](https://github.com/SQLCODE917/KoteKomi/blob/a91bbaceedd4885debad2c2a255e7b4f60cc8c4a/docs/2026-12-16-quoted-reporting-arguments.md)
- [continued `build upon` statement](https://github.com/SQLCODE917/KoteKomi/blob/3327d4779eb577738601f1669975c51b88c4bd1c/docs/2026-12-16-continued-quoted-build-upon.md)
- [quoted plan description](https://github.com/SQLCODE917/KoteKomi/blob/5e7d5e6612002f89bc928c7798cca74782ceedd1/docs/2026-12-17-quoted-plan-description.md)
- [quoted collaboration statement](https://github.com/SQLCODE917/KoteKomi/blob/26376bd3c1d108d733a8c276c37f658dba6cdaf9/docs/2026-12-17-quoted-collaboration-statement.md)

Issue [#47](https://github.com/SQLCODE917/KoteKomi/issues/47) retains the
Source-versus-Ledger evidence, limits, model controls, and human decisions.
