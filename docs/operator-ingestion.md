# Operator Guide: Ingestion, Replay, and Review

This guide describes the current ingestion workflow.
It matches the commands that `uv run kotekomi --help`, `uv run kotekomi-live-replay --help`,
and the scripts in `scripts/` accept.

Legacy manual construction retains one attached nominal descriptive title in a contiguous subject phrase.
Its object completion retains either a supported participial complement or one contiguous nominal appositive description.
A nominal description permits one outer prepositional complement with nested noun content.
Competing descriptions, clauses, coordination, and disconnected descriptions retain explicit holds in this legacy path.
A complete native source choice instead carries the exact verified roles, complement extent and qualifiers.
Month/year time expressions retain exact Source characters, including doubled spaces, without a boundary comma.

Recomposition validates statement evidence and includes an explicit evidence-link specification in the pending Assertion ProposedChange.
Retry replays that validation and preserves the existing proposal.
Recomposition validates its ingestion inputs once per command.
Recomposition reuses those validated inputs within the command and loads current review state through its transaction.
Every new command reloads and validates its inputs; changed or corrupt token artifacts cannot use a cross-command cache.
The Assertion remains proposed until the operator separately approves it through the review operation.
Source-report acceptance records what the Source reports; it does not independently establish world truth.

## 1. Configure the runtime

KoteKomi reads one TOML file.
Pass it with `--config <path>` or place it at the default location.

```toml
ledger_path = "/absolute/path/kotekomi.db"
archive_path = "/absolute/path/archive"
runtime_profile = "hp8-canonical"

[processing]
representation_policy_version = "deposited-source-v1"

[runtime_profiles.hp8-canonical]
adapter = "lm_studio"
endpoint = "http://127.0.0.1:1234/v1"
model = "qwen2.5-14b-instruct"
timeout_seconds = 300
context_tokens = 32768
max_output_tokens = 4096

[model_resources]
root = "/absolute/path/model-resources"
```

For local extraction use the built-in `runtime_profile = "lm-studio"` or your named local profile above.
To use GPT-5.4 mini, set `OPENAI_API_KEY` in the process that launches KoteKomi and change only the top-level line to `runtime_profile = "openai"`.
Keep local endpoint and model overrides under `[runtime_profiles.lm-studio]` or the named local profile because `[model_runtime]` applies globally.
OpenAI receives rendered prompts and Source excerpts even during token counting.
Keep private material on the local profile unless you have permission to send it.
The [runtime design](2026-12-12-extraction-runtime-profiles.md) describes what stays local.
A GitHub Actions secret applies only to jobs that explicitly receive it.

Use `runtime_profile = "fixture"` only for deterministic local checks.
A fixture run uses deterministic analyzer and model responses.
To enable the optional local HanLP specialist, use the explicit [runtime configuration](agent/model-runtime.md#optional-predicate-and-argument-specialist).
The specialist uses preinstalled pinned assets and does not download models during ingestion.

## 2. Fresh ingestion

Terminal ingestion persists extraction and the derived composition outcomes.
The installed command supervises one worker running the same ingestion workflow.
A fatal worker exit closes only that admitted Run after the supervisor confirms
the child stopped. Its exact observed exit or signal is reported; a POSIX
signal uses the conventional shell exit code (128 plus the signal number).
Committed paragraph receipts and graph deltas remain available even when
document coverage was not completed. Ctrl-C and a catchable supervisor
termination stop the owned worker before recording an interruption. No timeout
or earlier running Ledger row by itself proves a worker stopped.
If the supervisor itself cannot survive (for example a hard kill), the Run
may remain open; inspect its committed prefix rather than inferring completion.

```bash
uv run kotekomi --config <kotekomi.toml> ingest <source-file> --url <source-url>
```

For bounded real-source qualification only, add
`--named-source-context` to the same `ingest` command. This temporarily pins
the named-source policy and marked-occurrence prompt into static Paragraph Work.
The first OFF-to-ON ingestion therefore requalifies Work, including HP-1.
Within the same ON policy, an unchanged packet reuses its exact receipt; a
changed relevant packet reuses verified HP-1 evidence. Empty relevant context
remains source-only within that policy. This is not a second model or pipeline;
normal context-enabled ingestion and removal of the qualification flag require
actual source verification and adoption.

Interactive or plain live ingestion runs the same workflow and adds presentation.

```bash
uv run kotekomi-live-replay --config <kotekomi.toml> --source <source-file> \
  --url <source-url> --state-root <state-root>
```

Add `--plain` for ANSI-free output. Without a terminal, the command selects plain output.
`--paragraph <n>` selects the displayed paragraph by its one-based ordinal.
Fresh ingestion processes the whole Source.
For an unchanged successful PDF processing task, the Pipeline can reuse its verified representation and complete page accounting.
It records a separate REUSED attempt and retains the original output and provenance without invoking the parser again.
A changed source, processor profile or build identity is a miss.
Accounting that cannot faithfully replay remains a conservative miss; missing or altered referenced evidence rejects reuse.
When constructing post-capture review tokens, the Pipeline can reuse one verified HP-4 analysis only when its whole-paragraph input bytes and analyzer identity match exactly.
Otherwise the existing whole-paragraph analyzer runs.

Ordinary ingestion first reuses an eligible exact direct Source Event interpretation.
With the optional specialist, native role receipts can bind additional complete literal Events and source-described role assignments.
The subject must resolve to an eligible exact named candidate.
Presentation, complete-Proposition Source support and NLI must qualify that same meaning before the document reconciliation proposes an Assertion.
A closed quoted or prospective reported object can be evidence of the outer Event, not a separate realized inner action.
Ambiguous identity, incomplete content, unresolved presentation or unsupported qualifier leave a visible hold.
Native morphology and role geometry alone are not semantic authority.
This does not enable the optional governed frame classification or accept an Assertion.

For a bounded replay of one retained HP-4 Preview, the existing semantic command offers
`extraction build-event-semantics --preview-id <htp_...> --direct-source-assertions`.
It uses the same direct admission and may request local model inference. A standalone
preview or HP-7 submission is not a new whole-Document ingestion.

Terminal and Live Ingestion persist the same semantic outcome: extraction, the coverage report,
and one composition record per Event. Saved Replay opens that state without ingestion.
A composition failure can leave the Source capture successful with exit code zero.
Inspect the typed Run, coverage report and composition outcomes rather than treating exit zero as complete intelligence.

## 3. Durable output paths

| Path | Content |
|---|---|
| `<state-root>/kotekomi.db` | Ledger |
| `<state-root>/archive/` | Archive |
| `<state-root>/token-artifacts/<paragraph-node>.json` | Pinned dependency tokens for one Event-bearing paragraph |
| `<state-root>/composition-outcomes/<event-id>.json` | One Event composition outcome |

A composition outcome is either a hold with a hold reason or a composed Assertion with
supporting spans.

`kotekomi ingestions composition <run>` reports proposal review separately from the saved composition status.
A composed row shows any proposal that matches its Source, Document and exact Assertion evidence.
An accepted Assertion ID appears only when the matching review and the canonical Ledger record carry that evidence.

In a copied paragraph summary, an artifact handle uses the `archive/` namespace.
If the summary includes `context.archive_root`, resolve the part after `archive/`
under that configured Archive. Otherwise, resolve the full handle under
`context.state_root`.

## 4. Saved replay

Saved replay reads persisted state and starts no ingestion.
Point it at an existing state root.

```bash
uv run kotekomi-live-replay --state-root <state-root>
```

Plain replay (`--plain` or output without a terminal) prepares the display before printing,
then applies any requested `--delay` between phase results. Use Live Ingestion to see
progress while ingestion runs.

`--state-root` selects that directory's `kotekomi.db`. Replay uses the Archive from
`--config` or the state's `kotekomi.toml` when the configuration resolves to that Ledger.
Without a matching configuration, replay uses the sibling `archive/`.
A missing configured Archive is an error.

`--ingestion-run <igr_...>` selects one stored Run. Full replay requires committed document
coverage. While the original worker is running, reopen one paragraph with
`--ingestion-run <igr_...> --paragraph <n>` after the Archive publishes its receipt and the
Ledger commits the Run's receipt link.
That read opens the verified paragraph directly. The original terminal still owns its
worker and quitting that terminal cancels unfinished ingestion.

After document closure, `kotekomi ingestions paragraph <igr_...> --node <nod_...>` verifies
Run membership through the paragraph receipt. Before closure, add
`--phase <phase> --artifact-id <id> --sha256 <digest>` from the copied handle.
The `explicit_artifact` result verifies only the artifact's identity, digest, and paragraph.

The live screen shows a `composition` section for every Event that realized a trigger.
Press `w` to switch between the annotated body and the scrollable output pane.
The output pane keeps warning and error lines that ingestion wrote to its error stream.
Press `c` to copy the current paragraph summary.
`[` and `]` move between paragraphs.

The eighth inspection layer, **Assertions**, shows persisted composition outcomes separately from extraction phases.
Press `a` to select a composed Assertion; when none exists, it selects a held Event.
Press `n` or `p` to cycle through all visible annotations, including composition.
Press `8` to hide or show the Assertions layer.
Selecting an Assertion highlights its subject, Event trigger, and object together in the source text.
The inspector shows the selected source-bound subject, predicate, object, Assertion state, proposal review state, and evidence IDs.
A proposed Assertion with a pending ProposedChange remains distinct from an accepted Assertion.
Press `c` to copy the visible records, including composition IDs, linked spans, review handles, and the outcome file path and digest.
Hidden composition records are excluded from the copied summary.

Click an underlined Source span to inspect its owning evidence.
When evidence overlaps, choose its source-attached annotation label or use **n** and **p**.
The inspector shows the IngestionRun, exact TextView range, and validated evidence identity and digest.
A native PDF citation is visible from Source capture before HP-2 completes.
Its exact marker links to the bibliography node and every supported authored outgoing URL as inert Source evidence, without opening the URL.
The native role candidates show their exact source spans and parser metadata, separately from pending and accepted Assertions.
Document completion still waits for coverage and closure.

To reopen a stage witness, press **c** while it is selected and save the copied JSON to a file.
After the Run commits that paragraph's receipt link, reopen the witness with:

```bash
uv run kotekomi-live-replay --state-root <state-root> --witness-summary witness.json
```

Replay checks the selected record and exact TextView range against the copied Run.
A semantic witness requires its completed stage and Archive digest.
A native Source reference instead requires its immutable Source bundle and reference digests.
Saved replay can reopen that Source witness after the Run commits the first matching paragraph receipt.

To see which Source regions HP-1 left out of the saved context for a completed Run's paragraph:

```bash
uv run kotekomi ingestions paragraph <igr_...> --node <nod_...> --phase hp1_mentions --context-exclusions
```

The result includes the ContextManifest ID and digest, each saved exclusion reason, the exact half-open span in its TextView, and the SourceRegion IDs.
An empty `regions` list means that manifest recorded no exclusions.

## 5. Review graph changes

Open the local graph review workspace for a captured ingestion:

```bash
uv run kotekomi --config <config> review ui --ingestion-run <igr_...> --reviewer <name>
```

Review the exact source and prepare the graph patch before accepting it.
A source-qualified statement can include independently resolved named participants or a report recipient as exact roles of the same Assertion.
The recipient remains separate from the literal object; an optional Event need not be accepted.
An unavailable optional participant identity stays unlinked without changing the literal statement.
An unresolved required subject stays held. Reported prospective content remains reported content.

Enable **Include held / history** to inspect held Event candidates.
Enable **Held with source choices** to scan the held queue for explicitly offered human source choices.
This optional scan verifies exact source proof for the displayed revision and does not run on the normal board.
An offered choice is not yet an approval-ready plan.
The scan does not automatically select a candidate or replace the current draft; a stale result is discarded.

For supported held review, choose the exact occurrence, identity, source authority and predicate, then preview the human construction.
Explicitly review an existing pending identity of the chosen kind in the same patch instead of creating a duplicate.
A different kind remains an explicit human correction, not acceptance of the conflicting source candidate.
When the Source has an independently grounded subject reference, confirm the exact earlier antecedent separately from the identity choice.
If an exact signing-object title is offered, explicitly confirm the full quoted source object.
When the complete native or bounded source-only choice is offered, explicitly confirm the source statement and each selected participant role.
Approval of a source-only statement writes the reviewed identities and one source Assertion.
The optional Event stays pending, and any unsupported remainder stays unasserted.
For the supported single-subject Event construction, approval also writes the selected Event connection.
Rejecting the optional Event affects only that selected Event.
The manual Assertion is human-authored, not a new machine qualification.

The CLI uses `review board --patch <pcg_...>`, `review plan --held-choice <choice.json>` with the exact displayed revisions, and `review commit` for the same supported path. Add `--held-choices` to `review board` to request the held-choice summary. The exact-ID legacy Event commands below remain for historical or unsupported manual construction; unlike graph patch preview, `review decide` immediately accepts its identity prerequisites.

Ingestion produces grounding candidates, not accepted identities.
The review commands read stored ingestion records, so the operator supplies decisions only:
no IDs, no evidence selectors, no dependency tokens, and no recomposition JSON.

1. List the runs and find the Event ID:

```bash
uv run kotekomi ingestions list
uv run kotekomi ingestions show <igr_...>
```

Use the saved IngestionRun to see which Event packets offer a decision in the Review Queue.

```bash
uv run kotekomi --config <config> review list --run <igr_...> --record-type Event
```

The queue limits this view to the selected IngestionRun's ChangeSet. Ready Events appear before other Event rows. Each blocked packet shows its reason. The saved Intelligence Viewer shows the same readiness beside the Event. A ready packet still requires the operator's identity, predicate and attribution decisions. A reviewed packet describes a recorded construction decision. Any resulting Assertion ProposedChange has its own review status.

When a changed ingestion plan submits the same source-owned record and evidence again, HP-9 supersedes the earlier pending proposal in the same publication transaction. A previous review decision stays authoritative; replay never reopens an approved, edited or rejected proposal. Distinct records or evidence remain separate, and the superseded proposals and their provenance stay inspectable. An exact plan replay does not change the Ledger. During Standing Fact acceptance, HP-9 owns the canonical identity mapping and HP-10 retains the exact source-qualified parent; validate both rather than comparing reconciled IDs to unreconciled IDs.

2. Open the Event's review packet. It shows the source passage, the trigger, the
   statement span, the review candidates, the required decisions, and any hold:

```bash
uv run kotekomi --config <config> review event-packet --run <igr_...> --event <sge_...>
```

An `event_scope_unresolved` hold shows an exact governing verb and action from the saved dependency analysis. For example, `threatened` governs `close` in “Leaders threatened to close the depot.” The action requires a separate determination of what the Source claims. Review decisions, approval, edit, and recomposition preserve the hold. Review the governing Event and neighboring independent Events through their own packets.

When the saved evidence identifies one exact controller, the Event packet can show a clause covering the controller, governor, action, and object. `governed_action_evidence` includes that clause and the full support EvidenceTarget. The child statement keeps its unresolved scope.

To look up additional candidates without another ingestion, pass a local Wikidata CSV to the same command.

```bash
uv run kotekomi --config <config> review event-packet --run <igr_...> --event <sge_...> --wikidata-snapshot docs/examples/wikidata-ai.csv
```

The [example](examples/wikidata-ai.csv) contains three hand-selected Wikidata entries for a known label, an alias and an already ranked identity.
It demonstrates retrieval on known cases. KoteKomi loads it only when requested.
The packet includes the file's SHA-256 and separate `supplemental_candidates` for each mention.
Review the label, description and matched name. A current name can differ from the name used at the time of an Event.
The lookup normalizes Unicode to NFC, folds case and collapses whitespace. It preserves distinct identities with the same name and omits already ranked IDs.
No lookup changes a score, selects an identity or writes to the Ledger.

To refresh coverage independently of ReFinED, run this example in the [Wikidata Query Service](https://query.wikidata.org/) and download CSV.
It selects entities whose industry is artificial intelligence. Change the industry to suit the Document.
Use a file of at most 8 MiB with the four columns in the order shown.
Only the public query goes to Wikidata. The Pipeline reads the downloaded file locally.

```sparql
SELECT DISTINCT ?item ?itemLabel ?itemDescription ?alias WHERE {
  ?item wdt:P452 wd:Q11660 .
  ?item rdfs:label ?itemLabel . FILTER(LANG(?itemLabel) = "en")
  OPTIONAL { ?item schema:description ?itemDescription . FILTER(LANG(?itemDescription) = "en") }
  OPTIONAL { ?item skos:altLabel ?alias . FILTER(LANG(?alias) IN ("en", "mul")) }
}
ORDER BY ?item ?alias
```

3. Record the reviewed decision. `--identity new:<name>` proposes a new identity;
   `--identity existing:<act_...|org_...>` links an existing one. An accepted
   occurrence may sit inside the selected boundary, for example `US` inside `the US`:

```bash
uv run kotekomi --config <config> review decide --run <igr_...> --event <sge_...> \
  --candidate-text "<exact candidate text>" --candidate-start <start> \
  --identity-kind <actor|organization> \
  --identity <new:Name|existing:id> --predicate <predicate> \
  --assertion-type reported_observation \
  --source-authority secondary \
  --attribution-basis direct_document \
  --reviewer <name>
```

When a plain directly reported action has an exact subject omitted from grounding,
the packet may offer `source_subject_option`. Review the displayed subject, action
and object together. Add `--source-subject-option <id>` to the same command and
use its exact occurrence, `--identity-kind actor` and `--identity new:<exact text>`.
This is an explicitly reviewed occurrence-local Actor, not a global name match
or a new extracted mention. Recomposition proposes a pending Assertion only.
The option binds the source and analysis; a stale option or changed claim cannot
approve the Assertion. Modal, attributed, unclosed quoted and otherwise unsupported
scope remains held.

When the packet lists `subject_members`, select one occurrence for each member.
Use the candidate text and start offset from that packet.
Repeat `--also-subject TEXT START KIND IDENTITY` for each additional member.
For “Mrs. Reynolds and Mr. Darcy welcomed the visitors.” the decision can look like this.

```bash
uv run kotekomi --config <config> review decide --run <igr_...> --event <sge_...> \
  --candidate-text "Mrs. Reynolds" --candidate-start 0 \
  --identity-kind actor --identity "new:Mrs. Reynolds" \
  --also-subject "Mr. Darcy" 18 actor "new:Mr. Darcy" \
  --predicate welcomed --assertion-type reported_observation \
  --source-authority secondary --attribution-basis direct_document --reviewer operator
```

If any member lacks a matching candidate, defer the group.
A partial decision saves no identities.
Recomposition adds both participants to the same pending Event and proposes one Assertion about the group.
Retrying the same choices in a different order preserves source order.

### Reviewing a complete action

For “Emma Willard and Mary Lyon led the way”, the grammatical object is “the way”.
The packet also offers `predicate_candidate` with the exact span “led the way”, the predicate `led_the_way` and no object.
Use `--predicate led_the_way` in the same decision to select that reading.
Use `--predicate led` to retain the literal object instead.
The same choice applies to a single subject.
The Event trigger can also be a noun.
For “Miss Pross took charge”, the packet keeps “charge” as the trigger and offers `took_charge`.
For “Caleb and Miriam made progress”, choose both subjects and `made_progress` on the same Event.
Inspection highlights the full action after recomposition.
Keep “with England” as the separate complement in “Portugal made an alliance with England”.
Defer when the meaning is unclear.
No phrase becomes a complete action without review.

Only an affirmative verb and a matching unmodified noun phrase from the supported expressions can produce this suggestion.
Check the context before choosing. “Broke the ice” can describe a literal action.
Recomposition verifies the source phrase and preserves it in `qualifiers.predicate_phrase`.
The stored predicate and any subsequent approval must match the chosen search key.

### Identity diagnostics

Each packet candidate reports `type_consistency` for the linker's first external identity.
Inspect `type_evidence` for predicted classes, confidence values and the native class check.
The `linked_entity_classes` field names the Wikidata ID and its classes.
A `compatible` result indicates a passed check and can describe many different identities.
A `conflicting` result flags a possible mismatch.
Missing predictions, missing linked classes, no check or a NIL first candidate give `insufficient_evidence`.
All three outcomes leave the operator free to select a local identity.

Copy `exact_text` and `start` from the same entry in the packet's `candidates` list.
The start counts characters from zero in the paragraph, including repeated spaces.
For example, `--candidate-text Anthropic --candidate-start 262` selects that specific mention.
You can omit the start when the text occurs in only one candidate.
Ambiguous text or a mismatched start stops the decision before any write.

When two Events refer to the same mention, select the same start and identity for both.
You can use `--identity existing:<id>` with the first decision's `subject_identity_id`.
Each Event gets a separate review and keeps its reviewer.
Both reviews reference the original occurrence and its evidence.
A different identity at that occurrence stops the decision.

The command accepts the identity occurrence, its replayable `EvidenceTarget`, the
occurrence association, and a `ProvenanceActivity` together, and stores one approved
construction review bound to the run, paragraph, and source digest.
A repeated identical decision returns the stored review and writes nothing; a different
decision for the same Event is rejected.
`--assertion-type` accepts only `reported_observation`.
`--source-authority` accepts `primary`, `secondary`, `tertiary`, or `unknown`.
`--attribution-basis` accepts only `direct_document`.
Unsupported values fail with parser exit code 2 before configuration or review-packet access.

4. A review hold stays visible. `unsupported_object_complement` means the object governs a
   clause or coordination this construction cannot represent; the Event stays held and no
   Assertion is proposed.

## 6. Explicit recomposition

Approval does not recompose automatically. Recomposition loads the stored tokens, the
constituent inventory, the accepted occurrence, the statement evidence, and the reviewed
decisions, then runs the retained composition path:

```bash
uv run kotekomi --config <config> review recompose --run <igr_...> --event <sge_...>
uv run kotekomi review list --record-type Assertion
```

Use the Run from the saved construction review for recomposition, even when a later Run reuses the same paragraph receipts.
The command prints the composed outcome and writes it through the same composition store
as ingestion and replay. The Assertion is `proposed`: a pending `ProposedChange` appears in
`review list`, and accepting it remains a separate review action.
Structural composition does not establish complete Source meaning.
Compare the proposed object, essential complements, and time bounds with the full Source before acceptance.
Reject incomplete proposals through the review operation; their rejected status remains visible in saved replay.
`scripts/recompose_ingested_event.py` remains available when a full recomposition request
is already prepared.

## 7. Completion checks

- Ingestion exits with code 0 and the Ledger holds one new IngestionRun.
- `<state-root>/composition-outcomes/` holds one record per Event the run realized.
- Every record names either a hold reason or a composed Assertion with a supporting span.
- Saved replay starts no ingestion and shows the same composition status.
- After an accepted occurrence and explicit recomposition, the same Event reports composed.

## 8. Warning and error output

Ingestion writes warnings to the error stream.
The interactive screen shows those lines in the output pane, so a warning is not lost when
the screen redraws.
Plain and terminal modes write them directly to standard error.
A derived composition failure appears as one `Composition pass failed: ...` line.

## 9. Complete phrases and supported time

The review packet shows each selected participant and object phrase with its exact source coordinates.
Selection retains an exact candidate first.
One covering candidate can complete the same contiguous noun phrase with one direct outer prepositional complement.
Nested content within that complement remains supported.
Ambiguous candidates, unrelated attachments, clauses, appositives, and coordination retain the existing boundary gaps.

The existing `review event-packet` output includes `time_qualifier` coordinates and text.
A supported date or relative-time expression appears exactly as the Source spells it.
For example, `in  2012` retains both spaces, and `Prior to the dispute` remains relative text.
The statement EvidenceTarget covers that time text as well as the selected arguments and trigger.
After the required decision and `review recompose`, the proposed Assertion carries the same text in `qualifiers.time`.
The pending Assertion ProposedChange and saved replay preserve that value.
Place, instrumental, coordinated, clausal, and multiple-oblique content remain explicitly held when unsupported.

The [IPI production promotion](2026-11-10-ipi-production-promotion.md) retains partial development gains only.
The recorded IPI development result improved from 0/8 to 3/8, while the reserved result remained 0/8.
The delegated assessment did not establish reduced human effort.
IPI's package target remains **Target not met**.
The portable regressions reuse development captures and establish no new accuracy or transfer claim.
