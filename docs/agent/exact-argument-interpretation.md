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

HP-2 retains an exact specialist-owned prior Source span separately from an
upstream MentionCandidate. A unique determiner-bounded cluster span must align
with the exact target suffix and lexical head before bounded semantic reference
validation. Ambiguous, unsupported or declined evidence holds. A resolved
source-only antecedent is not named-entity authority for HP-3 or Event identity.

`source_token_windows.py` projects a specialist's pretokenized role intervals
against the original validated linguistic token IDs and Source characters.
Require exact token echo and pinned support/HP-2 identities when carrying a
role's existing reference decisions. A parser sentence window is geometry,
not complete semantic scope: keep the entire Source and trace, and leave
current admission, attribution, qualification and publication gates unchanged.

A provider-neutral PredicateArgumentReceipt retains the exact HP-4 parent and
linguistic trace, model fingerprint, raw adapter result digest, token intervals,
and projected ranges in HP-6's existing ExtractionStageTrace. Cold inspection
reprojects the retained candidate evidence and refuses changed lineage or
geometry. Complete geometry is not a supported Proposition. When ordinary
direct-source admission has no candidate, a complete literal specialist
packet can supply its ranges. Missing or ambiguous roles remain held. The
existing presentation task must independently confirm an affirmed, actual,
source-narrated outer Event, then the same Source-support and NLI gates must
qualify the complete Proposition. HP-2 reference decisions travel with the
literal roles without becoming named-entity authority. Other presentations
remain held.

The ordinary paragraph composition operation consumes receipts only against
their exact retained HP-4 parent and builds one HP-7/HP-10 plan, keeping sibling
meanings. HP-9 reconciles the complete plans and owns pending publication and
review replay. Its specialist proof digest retains exact geometry, reference
decisions, model pins and semantic evidence; only the two known trace wrappers
may vary without creating new review work. Changed evidence remains reviewable.
Do not append a second standalone paragraph plan to an existing document.
No specialist provider is installed or enabled by this contract.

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
