# TDD: Hybrid Entity Identity Grounding

- Status: Accepted
- Program: [Hybrid Intelligence Extraction Pipeline](2026-09-01-hybrid-intelligence-extraction-pipeline.md)
- Increment: HP-3
- Depends on: [Hybrid Document Reference Resolution](2026-09-01-hybrid-document-reference-resolution.md)
- Scope: derived candidate evidence only

## Context & Problem

HP-1 preserves source-valid MentionCandidates and separates referentiality from contextual kind.

HP-2 resolves only source-verifiable document aliases and preserves ambiguous references.

Neither stage says which external entity a specific source expression might denote.

ReFinED can propose ranked Wikidata candidates from caller-owned spans.

Its highest-scored candidate is fallible model evidence, not an identity decision.

HP-3 sends only eligible exact mentions to a pinned offline ReFinED worker.

HP-3 publishes every returned rank, including NIL, in one immutable HybridEntityGroundingPreview.

HP-3 never resolves an Entity, invokes a language model, creates a ProposedChange, or writes accepted intelligence.

### Terms

**EntityGroundingEligibility** means the terminal HP-3 inclusion or exclusion decision for one HP-1 MentionCandidate.

**EntityLinkCandidate** means one ranked Wikidata or NIL candidate proposed by the entity-linking model.

**ExternalEntityClass** means one raw Wikidata class identifier and label from the pinned ReFinED
linked-entity class closure.

**EntityLinkEvidence** means one MentionCandidate's exact source span, ReFinED coarse mention type,
complete ranked candidates, raw top-linked-entity classes, and model lineage.

**HybridEntityGroundingPreview** means the immutable derived result of one HP-3 run.

### Primary flow

1. An operator selects one immutable HybridReferencePreview.
2. The Pipeline verifies the HP-2 Preview, its HP-1 parent, ContextManifest, and accepted DocumentRepresentationBundle.
3. The Application Layer records one eligibility result for every HP-1 MentionCandidate.
4. The Application Layer groups eligible exact spans by their authoritative SourceSegment.
5. A pinned offline ReFinED worker proposes ranked Wikidata or NIL candidates.
6. KoteKomi validates source alignment, coarse mention type, candidate ordering, identities, scores,
   titles, and the class closure of the top linked entity.
7. The Pipeline archives model output, task/run lineage, traces, and one immutable Preview.

## Goals

- A reviewer can inspect external identity candidates only for source expressions already judged specific.
- A reviewer can trace every candidate to exact authoritative characters and one pinned model run.
- A reviewer can see NIL, runtime failures, and excluded mentions without hidden fallback behavior.
- Replaying the same parent and model evidence produces equivalent candidate evidence.
- The operation changes no accepted intelligence.

## Requirements

### Parent evidence

- HGP-01: The command requires one HybridReferencePreview ID.
- HGP-02: The Pipeline strictly validates the HP-2 Preview's canonical bytes and SHA-256.
- HGP-03: The Pipeline loads and validates the HP-1 parent named by HP-2.
- HGP-04: The HP-1 digest must equal the digest recorded by HP-2.
- HGP-05: The Pipeline rejects a blocked HP-1 parent.
- HGP-06: The Pipeline loads the accepted DocumentRepresentationBundle named by HP-1.
- HGP-07: The Pipeline loads the exact ContextManifest named by HP-1 and validates its representation lineage.
- HGP-08: MentionCandidate text, offsets, SourceSegment identity, and source digest must match authoritative characters.

### Eligibility

- HGE-01: HP-3 records one EntityGroundingEligibility for every HP-1 MentionCandidate.
- HGE-02: A candidate is eligible only when HP-1 selected its boundary.
- HGE-03: A candidate is eligible only when its MentionInterpretation referentiality is `specific_entity`.
- HGE-04: A candidate with an ambiguous HP-1 boundary is ineligible.
- HGE-05: A candidate with a missing MentionInterpretation is ineligible.
- HGE-06: A candidate with generic, unclear, or anaphoric referentiality is ineligible.
- HGE-07: A candidate with an ambiguous or anaphoric HP-2 ReferenceDecision is ineligible.
- HGE-08: A uniquely resolved explicit alias is eligible and retains its HP-2 decision ID.
- HGE-09: An unmatched explicit alias such as `NIST` remains eligible when HP-1 judged it specific.
- HGE-10: Each exclusion uses one named reason and remains visible in the Preview.

### Entity-linking boundary

- HGL-01: The Application Layer defines an ontology-neutral EntityLinkingPort.
- HGL-02: One request contains one exact SourceSegment and ordered eligible MentionCandidates from that segment.
- HGL-03: The Adapter uses ReFinED caller-supplied-span mode.
- HGL-04: ReFinED runs with `apply_class_check=true`, `prune_ner_types=true`, and `return_special_spans=false`.
- HGL-05: ReFinED downloads are disabled during grounding.
- HGL-06: Runtime Python, worker script, resource directory, timeout, package revision, model identity, and resource digest are pinned.
- HGL-07: The worker uses standard output only for line-delimited canonical JSON and sends diagnostics to standard error.
- HGL-08: The worker emits every ReFinED top-k rank, including NIL.
- HGL-09: A knowledge-base candidate has a valid Wikidata `Q` identifier.
- HGL-10: A NIL candidate has no Wikidata identifier or Wikipedia title.
- HGL-11: Ranks are contiguous, start at one, and contain no duplicate external identity.
- HGL-12: Every score is finite.
- HGL-13: Every Wikipedia title is looked up using that ranked candidate's own Wikidata identifier.
- HGL-14: The Adapter rejects changed, reordered, missing, or extra source spans.
- HGL-15: The Adapter rejects malformed output rather than dropping or repairing it.
- HGL-16: ReFinED scores remain model scores and never become evidence confidence.
- HGL-17: The worker preserves ReFinED's coarse mention type for each caller-owned span.
- HGL-18: A coarse mention type remains fallible specialist evidence and cannot itself select or
  accept an Entity identity.
- HGL-19: The worker emits the complete Wikidata-Q-class subset of the pinned class closure for the
  predicted top knowledge-base entity and binds it to that entity's Wikidata ID. ReFinED's
  relation-derived synthetic class features are not represented as Wikidata classes.
- HGL-20: Each external class has a valid Wikidata identifier and non-empty pinned label.
- HGL-21: The Adapter preserves raw external classes without mapping them to KoteKomi ontology
  kinds.
- HGL-22: External classes remain fallible identity evidence. They cannot select an identity,
  rewrite a source span, or create accepted intelligence.

### Type evidence and supplemental candidates

A reviewer inspecting a mention needs to see why a highly ranked external identity may be wrong and whether a newer knowledge base offers another identity.
The worker keeps the contextual type IDs, labels and confidence values and the raw class check result alongside the original ranking.
Only the top external identity has class evidence.
Report `insufficient_evidence` when the check, contextual predictions, or linked classes are absent, including a NIL first rank.
Otherwise report `conflicting` for a failed check and `compatible` for a passed check.
These values explain the ranking without changing any score, rank, hold, local decision or accepted identity.
Stored Previews retain their original evidence. A review cannot reconstruct missing predictions from an external title.

Event review can supplement all eligible mentions with exact labels and aliases from an explicitly supplied local Wikidata export.
Keep every distinct new match separate from the model ranking, with its matched name and export digest.
Keep multiple meanings visible, preserve NIL and allow local review even when a check fails.
An export can be replaced without running inference or writing to the Ledger or Archive.

Use the frozen announcement and its eight company mentions to test availability. Require the company when present under its exact label, unchanged original alternatives and decisions, and no duplicate identities.
This tests retrieval on known examples. The separate blinded comparison keeps its original inputs and thresholds.

### Execution evidence

- HGR-01: One SourceSegment request creates one immutable ExtractionTask and one ModelRun.
- HGR-02: The ExtractionTask binds the HP-1 ContextManifest and its digest.
- HGR-03: The task fingerprint binds exact input, policy, worker, model, package, schema, and resource identities.
- HGR-04: The complete canonical worker response is archived as raw ModelRun output.
- HGR-05: A successful run records its output digest, execution receipt, timing, and candidate counts.
- HGR-06: Runtime, protocol, resource, source-alignment, and Archive failures produce failed ModelRuns.
- HGR-07: Missing runtime configuration or resources is a typed blocked outcome, not a configuration crash.
- HGR-08: Every eligibility decision and link evidence item has one ExtractionStageTrace.
- HGR-09: Traces expose exact data in, data out, parent traces, and task/run IDs.

### Preview evidence

- HGV-01: The Preview contains its HP-2 parent ID and digest, HP-1 parent ID and digest, representation ID, and policy ID.
- HGV-02: The Preview contains every eligibility decision in source order.
- HGV-03: The Preview contains all successful EntityLinkEvidence, including coarse mention type, in
  source and rank order.
- HGV-03A: EntityLinkEvidence preserves raw top-linked-entity classes in stable class-ID order and
  identifies the linked entity to which those classes belong.
- HGV-04: The Preview contains all ExtractionTask IDs, ModelRun IDs, traces, and diagnostics.
- HGV-05: `complete` requires a complete HP-1 parent and successful execution of every eligible batch.
- HGV-06: `partial` results when HP-1 is partial or only some eligible batches fail.
- HGV-07: `blocked` results when every required eligible batch is unavailable or fails.
- HGV-08: A complete parent with no eligible candidates produces an empty complete Preview.
- HGV-09: The Preview uses canonical JSON, content-derived identity, immutable atomic Archive publication, and strict reload validation.
- HGV-10: Replay preserves independent ModelRun lineage and reports equivalent ranked candidates when pinned inputs and model evidence are equivalent.
- HGV-11: Changed authoritative input, parent evidence, policy, model evidence, or execution lineage changes the Preview identity.
- HGV-12: HP-3 creates no Entity, Assertion, ProposedChange, review decision, or accepted Ledger state.

### Configuration and CLI

- HGC-01: KoteKomi selects the `refined` Adapter from the managed Model Resource installation.
- HGC-02: Configuration can set a positive ReFinED `timeout_seconds` value.
- HGC-03: The [Model Resource readiness contract](2026-09-04-specialized-model-resource-readiness.md) selects ReFinED runtime paths.
- HGC-04: Unknown entity-linking keys or Adapter names fail configuration loading.
- HGC-05: The repository-owned worker script is selected by KoteKomi and is not caller-overridable.
- HGC-06: `kotekomi extraction ground-entities --preview-id <hp2-preview-id>` runs HP-3.
- HGC-07: Standard output identifies status, Preview ID, parent Preview ID, digest, and Archive path.
- HGC-08: A complete Preview exits zero; partial or blocked exits one.

## Proposed Architecture

```text
HP-2 Preview + HP-1 Preview + ContextManifest + accepted bundle
    |
    v
Application eligibility policy
    |
    +----> excluded eligibility evidence
    |
    v
EntityLinkingPort
    |
    v
Pinned offline ReFinED Adapter/worker
    |
    v
ranked Wikidata/NIL evidence + ModelRun + traces
    |
    v
immutable HybridEntityGroundingPreview
```

The Application Layer owns eligibility, terminal status, validation intent, and task/run recording.

The Adapter translates the pinned ReFinED protocol into Application DTOs.

The worker executes ReFinED and corrects only the upstream top-k title lookup defect by looking up each title from its own Wikidata identifier.

The Pipeline composes configuration, Ledger, Archive, Application use case, and rendering.

## Acceptance Criteria

- AC-HG-01: A unit test records exactly one eligibility result for every HP-1 candidate.
- AC-HG-02: Unit tests cover selected specific, boundary conflict, missing interpretation, generic, unclear, anaphoric, HP-2 ambiguous, HP-2 unresolved-anaphoric, resolved alias, and unmatched alias cases.
- AC-HG-03: Application tests prove eligible candidates are batched by exact SourceSegment and ineligible candidates are never sent to the Port.
- AC-HG-04: Application tests prove complete, partial, blocked, and empty-complete terminal states.
- AC-HG-05: Adapter tests prove strict protocol validation, offline flags, caller-span options,
  retained coarse mention type, finite scores, contiguous ranks, distinct Wikidata IDs, NIL, raw
  linked-entity classes, and exact source alignment.
- AC-HG-06: Worker tests prove each top-k Wikipedia title corresponds to that candidate's own
  Wikidata ID, coarse mention type survives the worker boundary, and linked-entity classes belong
  to the declared top entity.
- AC-HG-07: Archive tests prove immutable create, identical reuse, conflict rejection, and strict reload.
- AC-HG-08: Configuration tests prove default, positive, and invalid ReFinED timeout behavior.
- AC-HG-09: CLI tests prove complete and blocked rendering and exit codes.
- AC-HG-10: Tests prove one task/run/raw-output/receipt/trace chain per attempted SourceSegment.
- AC-HG-11: Tests prove HP-3 creates no ProposedChange or accepted intelligence.
- AC-HG-12: Fresh ingestion of the Anthropic PDF can produce HP-1, HP-2, and HP-3 evidence through public commands.
- AC-HG-13: The reviewed Anthropic source span returns Department of Defense (`Q11209`) at rank one.
- AC-HG-14: The reviewed AISI source span returns NIST (`Q176691`) at rank one.
- AC-HG-15: The evaluation records the pinned snapshot's known Anthropic-company and AISI identity misses without promoting incorrect identities or blocking closeout.
- AC-HG-16: Repeating the reviewed evaluation reports equivalent ranks and complete lineage after restart.
- AC-HG-17: Formatting, lint, typecheck, focused tests, and the full repository test suite pass.

## Reviewed Evaluation Contract

The machine-readable contract is [HP-3 Entity Grounding Gold v1](hp3-entity-grounding-gold-v1.json).

The Gold contract pins fixture byte digests and exact source segments from the current accepted
representation policy.

It deliberately does not pin representation, node, or SourceSegment IDs. Those IDs identify one
accepted interpretation and can legitimately change when the authoritative parser improves. The
fixture bytes, exact source characters, and source-text digest are the stable acceptance oracle;
each run must record its current representation and SourceSegment lineage in the HP-3 Preview.

`NIST` and `Department of Defense` are required rank-one wins.

`AISI` and `Anthropic` are known pinned-snapshot gaps.

Known gaps remain visible as evaluation misses and cannot become accepted identity.

## Not in Scope

- selecting or accepting one identity;
- Qwen reranking or adjudication;
- entity creation or alias persistence;
- cross-document identity clustering;
- network access or Wikidata lookup during grounding;
- threshold-based acceptance;
- ProposedChange or accepted Ledger writes;
- changing HP-1 or HP-2 semantics.

## Verification

```bash
uv run pytest packages/application/tests/test_hybrid_entity_grounding.py
uv run pytest packages/adapters/tests/test_refined_entity_linking.py
uv run pytest packages/adapters/tests/test_local_archive_store.py
uv run pytest packages/pipelines/tests/test_cli.py
uv run ruff format --check .
uv run ruff check .
uv run pyright
uv run pytest
```

The reviewed local-fixture acceptance additionally requires the two reviewed untracked PDFs and a
ready managed ReFinED Model Resource.

## Research Basis

[TAC Entity Discovery and Linking](https://catalog.ldc.upenn.edu/docs/LDC2019T02/guidelines/TAC_KBP_2015_EDL_Guidelines_V1.2.pdf) separates mention discovery from identity linking and retains NIL.

[ReFinED](https://aclanthology.org/2022.naacl-industry.24/) models NIL as an explicit entity-link candidate and evaluates ranked linking independently from mention discovery.

[ReFinED's official implementation](https://github.com/amazon-science/ReFinED) supports caller-supplied spans and offline pinned resources.
