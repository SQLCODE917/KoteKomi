# Domain Rules

## Canonical Terms

Use these exact terms.

| Term | Meaning |
|---|---|
| KoteKomi | The project. |
| Domain Core | The package that defines domain types, domain rules, and ontology semantics. |
| Application Layer | The package that implements use cases through Ports. |
| Adapter | A package that implements a Port for a tool. |
| Port | An interface that the Application Layer calls. |
| Pipeline | A command-line workflow that composes Application Layer use cases. |
| Ledger | The canonical local SQLite database. |
| Archive | The local file tree for Sources, Documents, Briefings, and exports. |
| Actor | A person or role-bearing entity. |
| Organization | A collective Agent with a common purpose beyond its current members that can act collectively. |
| Event | A bounded real-world happening with time, participants, and optional place. |
| EventMention | An embedded Event value that identifies exact head, expression, and support EvidenceTargets. |
| Place | A physical or virtual location. |
| Source | An external artifact that contains information. |
| Document | A local archived copy of a Source or extracted content from a Source. |
| SourceLineageRelation | A reviewed canonical relation between two distinct source Documents. |
| EvidenceTarget | A precise pointer to evidence inside a Document. |
| Assertion | An atomic statement about the world, a Source, another Assertion, or an inference. |
| Relationship | A typed edge between two domain objects. |
| EvidenceGraphEdge | A derived edge that maps one current Relationship to its evidence Contributions. |
| EvidenceGraphContribution | A derived trace from one Relationship support Assertion to validated EvidenceTargets. |
| EvidenceGraphLineageCluster | A derived group of contributing Documents connected by reviewed SourceLineageRelations. |
| EvidenceGraphLineageMembership | A derived mapping from a contributing Document to its lineage cluster. |
| EvidenceGraphProjectionManifest | A derived record that identifies one complete evidence graph snapshot. |
| EvidenceGraphExplanationRecord | A derived record of one Relationship explanation request. |
| ArgumentEdge | A typed edge between two Assertions. |
| Outcome | A real-world result linked to Actors, Organizations, Events, or Assertions. |
| ProvenanceActivity | A recorded action that created or changed domain records. |
| ProposedChange | A model-generated or script-generated change that awaits human review. |
| Briefing | A generated report that explains changed state since a previous Briefing. |
| Ontology Profile | The internal ontology used by the Domain Core. |
| EpistemicScope | The kind of claim an Assertion makes. |
| SourceAuthority | The authority level of Source evidence for an Assertion. |
| AttributionBasis | The way an Assertion attributes a claim to an Actor, Organization, or Source. |

Do not introduce synonyms for these terms.

## Ontology Profile

The Ontology Profile centers on Assertion.

The system uses Assertion rather than Fact.

An Assertion tracks uncertainty, contradiction, and inference.

An Organization can be formal or informal.

An Organization can be a company, agency, lab, publisher, university, nonprofit, think tank, or institution.

An Organization can be a government, department, court, legislature, administration, or military body.

An Organization can be a club, consortium, joint venture, collaboration, institutional network, or supranational body.

A bare country, region, or other Place is not an Organization.

A country expression denotes an Organization when the Source assigns its government collective agency.

The Ontology Profile maps to these external patterns:

| Standard pattern | KoteKomi use |
|---|---|
| W3C Organization | Organization, OrganizationalUnit, and collective Agent semantics |
| Wikidata statement model | Assertion subject-predicate-object pattern with qualifiers and references |
| W3C PROV-O | ProvenanceActivity model |
| Nanopublication pattern | Assertion plus provenance plus publication metadata |
| W3C Web Annotation | EvidenceTarget targeting |
| Simple Event Model | Event, Actor, Place, Time pattern |
| Grounded Annotation Framework | Event separation from source-bound EventMention evidence |
| CIDOC CRM | future reference for deeper Event modeling |
| AIF | ArgumentEdge semantics |
| Schema.org / ClaimReview | export format |

## Assertion Rules

An Assertion has either one subject entity or one subject value.

An Assertion retains its proposed relation label and exact evidence.
A canonical predicate is optional human classification, not an approval prerequisite.
Historical predicate-only Assertions retain their original meaning and bytes.
A proposed label may be a gloss; a source-qualified relation retains its exact subspan within existing EvidenceTarget evidence.
The graph displays that source wording without replacing the original label or optional classification.
An exact subject occurrence and a literal object may also retain their own bound source locators, independent of canonical entity identity.
Every present locator matches its exact EvidenceTarget; a literal endpoint does not create an entity or participant. Historical Assertions without these locators remain valid.
A complete native literal-subject proposition can qualify through the same presentation, source support and NLI route as a named proposition when exact subject, predicate and object are supported without unresolved scope or inferred role extent. Its graph patch requires no named subject or accepted Event; the exact sibling Event remains a candidate, not a second source-statement review.
The literal support task carries exact nested reference statuses without asserting identity; the complete source-worded proposition must be independently intelligible without selecting or inventing an essential unresolved referent.
An exact native outer-purpose role may qualify with the complete source statement when its entire interval belongs to one independently verified syntactic adjunct; preserve its stated aim separately from the literal object, manner and completed outcome, without asserting additional participants.
The verified graph query exposes supporting Assertion evidence and stored qualifiers, status and source authority, not newly inferred locator semantics; a stable accepted Assertion ID can select that evidence directly.
A verified Event and subject participant may be attached in the same approval.
A rejected, changed or incompatible Event draft does not block an independently qualified Assertion.
Post-capture Event review inventory retains exact tokens and initial holds; it does not recompose a qualified Assertion or supply imagined reviewed inputs. Explicit human Event composition uses the selected Event and its reviewed source evidence.
An explicitly reviewed source statement retains its exact relation expression, supported qualifiers and bounded literal independently of the optional Event.
A complete native source choice retains the full verified proposition; a bounded source-only choice leaves unsupported source content unasserted.
Only independently evidenced and explicitly selected participant identities join that same atomic review.
The review approves exact pending identities or reuses exact prior approvals.
Unsupported roles remain unlinked without changing the literal.
A report recipient retains its own role, separate from the literal object.
The graph reaches one Assertion from its independently evidenced participants; co-occurrence does not establish a relation between them.

An Assertion has either one object entity or one object value, except that a reviewed complete multiword action has neither. This exception requires the exact predicate phrase, a matching canonical predicate, the construction review and statement evidence.

An Assertion has an EpistemicScope.

An Assertion has a SourceAuthority.

An Assertion has an AttributionBasis.

An accepted Assertion has at least one ProvenanceActivity.

A Direct Assertion has at least one Source and EvidenceTarget.

A Direct Assertion has no supporting Assertion IDs.

An analytic inference has `assertion_type = analytic_inference`.

An analytic inference has `epistemic_scope = analytic_inference`.

A non-source analytic inference has `source_authority = not_applicable`.

A non-source analytic inference has `attribution_basis = not_applicable`.

An analytic inference has one or more supporting Assertion IDs.

An analytic inference has no direct Source or EvidenceTarget reference.

Every supporting Assertion chain ends in a Direct Assertion.

An attributed statement has `attributed_to_id`.
An explicitly reviewed source-reported statement may link its exact publisher as reporting origin, separately from its literal or entity subject and report recipient.
The verified graph can navigate from that publisher to the same accepted attributed Assertion without inferring actor participation or asserting the reported content as independently true.

A primary-source-backed Assertion has authority Source IDs and authority EvidenceTarget IDs.

A causal analytic inference has `causal_confidence`.

A contradiction creates an ArgumentEdge with `relation = contradicts`.

A superseded Assertion keeps its original record.

A successor Assertion names one predecessor through `supersedes_assertion_id`.

## ProposedChange Rules

A ProposedChange starts with `review_status = pending`.

A reviewer can approve, reject, or edit a ProposedChange.

An approved ProposedChange creates or updates accepted records.

A rejected ProposedChange remains in the Ledger.

An edited ProposedChange stores the original proposed JSON and the accepted JSON.

Each review action creates a ProvenanceActivity.

An equivalent replacement after explicit Event review renewal may supersede a pending ProposedChange.
The supersession preserves its historical payload and links the proposals through provenance.

A qualified Event-subject link is a read projection from one committed HP-9 Plan,
not a new Relationship, Assertion, or Event participant write. It carries the
exact validated source-report proposition, sibling EventMention, original
subject occurrence, canonical identity decision, support and reference lineage.
Pending links are review candidates, not accepted graph edges. This projection
marks a link accepted only when the unchanged approved Assertion (including its
exact qualified relation label), Event, and subject exist as matching accepted
Ledger records. Rejected, superseded, edited, missing or changed review evidence
remains held; independent validation of edited bindings is a separate concern.
The existing authenticated human Event participant delta also holds the original
link without changing or reinterpreting that review. The Application owner is
`project_qualified_event_subject_links`; it reuses one cold Plan replay for all
links and projects internally from that verified Plan. A live caller can later
reuse the verified Plan boundary without a second cold document rebuild.

The static Paragraph Work fingerprint pins the manifest and exact source.
`paragraph_execution_fingerprint` optionally binds one versioned semantic
context packet digest for that Work; the packet is Work-scoped, not keyed by a
Run, graph-base digest or global cursor. With no packet the receipt v1 ID and
canonical bytes are unchanged. The receipt v2 stores the selected packet
binding, and the live lookup and writer use the same execution fingerprint.
Coverage creation uses the Run's ordered committed checkpoint receipt IDs and
digests; cold replay reads the exact listed receipt rather than rediscovering
a cache variant, and closure checks those bindings against the closing Run.
The AnalysisRun's planned item uses the selected execution fingerprint.
A context-only variant miss reuses exact HP-1 evidence from an existing
verified v1 receipt, or the first verified contextual receipt linked by the
immutable static Work mention receipt binding. This is a receipt reference,
not a separate stage cache. The exact Source, manifest, prompt/schema, actual
task/ModelRun/trace and raw output are checked before reuse. Ordinary cold
receipt reads also check exact HP-1 execution trace and raw digest custody,
including abstained or invalid-output runs with retained digests.
A failed run with no recorded output digest does not require a raw output.
Explicitly reduced inspection of historical v1 receipts, bound to a persisted
legacy Run and ChangeSet, can omit the entire execution package without claiming
full execution verification. Current committed or complete receipts and
partially present historical execution require their exact retained proof.
HP-6 and HP-7 carry one verified HP-4 parent chain within an owning replay;
independent reads verify the chain again. Reused HP-1 carries
its original preview ID, digest, context manifest and execution lineage.
A missing or altered bound receipt is an error, not a new inference request.
The static mention binding itself is a compatibility seam, not new identity
authority. The ordinary ingestion API may explicitly request
`named_source_context_requested`; its separately pinned policy and bounded
named-source judgment are not the CLI default. After HP-1, the committed
graph fold selects a Work-scoped packet from its indexed, already committed
source prefix. Each prior occurrence retains its exact name, kind, source
position, authority and any qualified HP-10 organizational role proof.
Only a selected `SPECIFIC_ENTITY` person with a longer earlier name match
and one admitted prior identity with qualified role evidence is eligible for
the bounded same-referent judgment. Spelling alone is not a binding.
The bounded scheduler orders eligible target occurrences by exact source
start/end and MentionID after existing HP-2 reference decisions. It invokes
at most four judgments per paragraph and records later eligible targets as
explicit dispatch overflow while retaining their original candidate evidence.
The versioned judgment input visibly separates verbatim source text before,
at and after the selected occurrence in its exact SourceSegment.
Ambiguous, incompatible, overflowing or unsupported candidates remain held
without another model call; a reviewed prior occurrence can be carried as
evidence but is not by itself approval of the new occurrence. Earlier exact
occurrence authority and explicit source references retain precedence.
After the exact HP-10 receipt, the same scheduler can spend only the unused
paragraph allowance on a freshly qualified earlier Actor role in a distinct
exact current SourceSegment. All matching earlier evidence is checked for
competing identity authority; ambiguity holds, a same-segment role alone
cannot dispatch, and previously decided targets and future evidence are excluded. The committed v4
graph delta pins the pre-judgment append, exact receipt, preceding prefix and
all actual outcomes, including holds.
A supported judgment redirects only the new provisional handle, never its
MentionID, accepted graph or a historical closed HP-9 identity decision.
The original pinned prefix and exact retained judgment executions are checked
on cold read. Source-only paragraph receipts with no relevant early packet
use v1 within the opted policy. The pinned working graph reuses the normative
committed prefix and preserves its named redirects. The current/latest identity
API explicitly refuses named-enabled runs until a reviewed merge policy exists;
legacy source-only runs
retain their existing current-authority view.

The Application read owner `project_local_identities` folds ordered committed
paragraph receipts. A provisional handle identifies the exact admitted source
MentionID, representation and kind, never a spelling or batch cluster.
A unique exact source alias may bind provisional occurrences without human
approval; unresolved, ambiguous or wrong-kind references stay separate and
explicitly held. Verified accepted IdentityOccurrence evidence may redirect
an existing handle without changing its original occurrence. The read uses
current Ledger authority (including later review), not a historical claim
about what the early receipt knew. It retains the exact HP-9 candidate mapping,
graph-backed in current closure or legacy batch evidence for older Runs;
neither is accepted identity proof. Qualified role-reference context remains
separate from identity binding. No record or history is written.
At ordinary ingestion admission, `pin_accepted_graph_base` seals the exact
accepted graph records and direct identity/Assertion proof membership in the
existing Archive, addressed by SHA-256. The Run carries one immutable base
digest; successful admission requires verified archive availability.
Current admission also pins the document reconciliation policy on the Run,
independently of Paragraph Work fingerprints. HP-9 carries verified HP-10
parents and the exact committed graph prefix. It confines a supported Actor
redirect component to its exact source members and observed canonical name;
held short-name candidates do not regain a suffix merge, and accepted,
conflicting or unrelated members are not imported. Uninvolved legacy grouping
is unchanged. An effective reconciliation change uses Preview v3 with the
Run/base/delta proof; no effective change retains exact v2 bytes after graph
verification. Historical Runs retain their old v2 replay. HP-9 makes no new
model judgment or accepted graph write; existing exact source-semantic review
replay preserves prior decisions.
Unrelated captures or unreferenced EvidenceTargets are not graph members.
An old unpinned Run has no historical base view; unavailable or corrupted
pin evidence does not fall back to current state. `project_working_graph`
uses the same occurrence fold with accepted identity and evidence bodies from
that base, and overlays its ordered committed source prefix. The current
accepted head digest is a separate indicator, not a rebase or identity input.
If current-state validation or storage fails, that indicator is explicitly unavailable;
a valid pinned historical view remains readable.
Direct evidence and provenance payloads are pinned; indirect archive inputs
remain references, not a reconstructed history. Ordinary paragraph admission uses `bind_committed_graph_delta` to prepare
only the current indexed occurrence changes and persist their content-addressed
Archive delta before the immutable SQLite checkpoint is committed. The running
fold applies the exact changes only after the transaction commits; an orphan
Archive artifact from an interrupted or failed transaction is not graph
membership. Each delta binds the Run, pinned base, exact receipt SHA, source,
ordinal, previous delta SHA, typed stage/trace/plan references and current
identity changes. Source-grounded Event draft nodes and already-qualified
direct Event-subject edges retain original occurrence/proposition/support
authority before HP9; they are provisional, never accepted records or new
semantic judgments. The final HP9 mapping retains its existing review authority
and does not rewrite earlier deltas.

`read_committed_graph_prefix` is the normative cold read of the ordered
committed delta chain from one Ledger snapshot. It uses the same indexed fold
once, verifies exact receipt and delta proof, and refuses missing, foreign or
legacy NULL delta membership. The older source receipt/current identity
projections remain compatible reads, not reconstructed historical delta
records. No subscription, general context ranking, automatic rebase or graph editor
is introduced.

## Confidence Dimensions

Use separate confidence dimensions.

| Dimension | Meaning |
|---|---|
| `source_report_confidence` | Confidence that the Source said the thing. |
| `extraction_confidence` | Confidence that the system parsed the Source correctly. |
| `world_truth_confidence` | Confidence that the Assertion is true. |
| `causal_confidence` | Confidence that one thing caused or influenced another thing. |

"The Source said X" is not the same as "X is true."

## Briefing Rules

A Briefing compares current Ledger state with the previous Briefing.

A Briefing Markdown uses numbered citations for Source-backed Assertions.

A Briefing citation registry stores Source IDs and EvidenceTarget IDs for accepted Source-backed Assertions.

A Briefing stores numbered citations as structured derived data alongside the Markdown file.

Agents resolve Briefing citations through the structured citation registry, not by parsing Markdown.

Default human-facing Briefing Markdown does not expose raw canonical Domain IDs.

A Briefing labels analytic inferences.

A Briefing records the ProvenanceActivity that generated it.

A Briefing narrative is derived from accepted Ledger records.

A Briefing narrative does not introduce unsupported claims.

A Briefing narrative preserves Source, EvidenceTarget, Assertion, Relationship, ArgumentEdge, and Outcome boundaries.
