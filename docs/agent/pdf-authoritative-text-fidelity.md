# PDF Authoritative Text Fidelity

## Decision

The Docling representation path is the sole producer of authoritative PDF text.

KoteKomi stores that text unchanged in the accepted `DocumentRepresentationBundle`.

Poppler establishes the source page inventory before qpdf repairs an unencrypted PDF.

qpdf can repair only a source whose original bytes have a complete page inventory.

KoteKomi blocks a source with no original page inventory before a repaired derivative can reach Docling.

Their output must not rewrite or supplement authoritative text. Native link geometry can bind an existing exact Source span; it cannot repair missing text.

KoteKomi must reject a representation that loses a required source-text anchor.

KoteKomi must not add source-specific text fixers or a Docling-to-Poppler compatibility layer.

## Observed title loss

The canonical `anthropic-dod-dispute-v1` PDF contains this title text:

```text
Anthropic–United States Department of Defense dispute
```

The observed Docling representation stored an ASCII hyphen in place of the en dash.

The stored title therefore failed the locked exact-text anchor.

The PDF bytes were unchanged.

Poppler exposed the en dash during preflight inspection.

## Root Cause

KoteKomi passes `item.text` from the Docling extraction result into the authoritative representation.

The character substitution occurred before KoteKomi created the `DocumentRepresentationBundle`.

The observed versions were Docling 2.111.0 and docling-parse 7.8.0.

That dependency pin exposed no supported control for this character normalization. The tested force-backend-text and same-font options still produced an ASCII hyphen.

## Current Control

KoteKomi pins Docling 2.153.0 and docling-parse 7.28.0. The PDF adapter sets `PdfBackendOptions.do_char_normalization` to `False` and records the setting in the parser configuration identity.

The locked December PDF verifies the exact en dash in the persisted title, cold lexical retrieval, and deterministic re-ingest. Character fidelity for other PDFs depends on their own source evidence and exact anchors.

Each scenario locks the deposited PDF digest and required source-text anchors.

`kotekomi-agent test-ingest` reports `primary_text_fidelity_failed` when the primary representation omits a required anchor.

The command blocks canonical acceptance in that condition.

The anchor matcher compares NFC text with normalized whitespace.

The persisted representation retains Docling text unchanged.

Poppler remains an independent source-byte inspector.

Docling remains the only authoritative text producer.

## Why KoteKomi Does Not Patch Text

A cross-tool patch would create a second text authority.

It would hide parser defects behind an expanding set of character rules.

It would make the accepted representation depend on unrecorded agreement between independent tools.

It would also make retrieval and `ContextManifest` output differ from the primary representation.

The rejection gate keeps the defect visible and keeps one producer responsible for authoritative text.

## Transformation occurrences and content

A PDF transformation occurrence retains its exact page scope and input blob.
Different pages may produce identical raster bytes; those pages still have
distinct transformation IDs and their own OCR lineage. The content-addressed
Archive and Ledger retain the shared RawBlob once in first-use order.
A page-derived input must have been produced by an earlier occurrence for
that page, even when another page has identical bytes. Document-level source
or repair inputs remain valid for their covered pages.
Historical unique-output transformation IDs remain unchanged.

## Native furniture and repeated body text

Docling's explicit page header, footer or furniture content-layer label is
the normal furniture authority. Text recurrence alone cannot demote a body
paragraph, including OCR text and the only body occurrence on a page.
A missing embedded furniture label can be corroborated only by explicit
native furniture with the same literal text and exact source geometry on a
different page, and independently retained nonoverlapping body on the
candidate page. Ambiguous or differently placed body stays in the logical
view. The existing exact corroborated-heading restoration remains separate.

An explicit native furniture label can contradict a standard authored PDF
paragraph. On the existing tagged-scope decode, restore the whole Docling item
as a paragraph only when all its observed visible, non-artifact glyphs belong
uniquely to one authored paragraph, its exact non-whitespace text and geometry
match, and no other item, paragraph or table-cell evidence competes. Drawing-only
marked references can have no text glyph; their absence alone never authorizes
restoration. Keep Docling's literal text and original geometry unchanged.
Ambiguous, untagged or incomplete visible-item evidence stays native furniture.
The separate strict complete-MCID block and table partition remains unchanged.

## Native source references

QPDF retains the PDF-authored link object and its destination.
PDFium supplies the visible text inside the native annotation rectangle.
KoteKomi binds that text only to a unique exact Docling span wholly inside its Source region.

A supported named citation requires the authored name, exact visible marker, destination page, and unique printed bibliography label.
MediaWiki Cite anchors can include a normalized reference name before the global ID. The global ID is not necessarily the displayed ordinal: admit the supported name format only when the visible ordinal and unique printed target label independently corroborate it.
Raw destination coordinates remain metadata, not verified target-region geometry.
The typed DocumentReference preserves both Source endpoints; ambiguous bindings remain held.

For a verified citation target, KoteKomi retains each distinct authored HTTP(S) annotation whose visible text binds uniquely inside that bibliography node.
Keep the literal URL, annotation, Source range and region separately for each witness.
Reuse the same target evidence when multiple markers identify it.
An ambiguous, overlapping, unsupported or outside-scope link remains unattached to a citation target.
KoteKomi does not normalize, choose a preferred link, fetch the destination or establish its truth.

The Viewer can show this Source-owned evidence before semantic reference resolution.
Role closure can account for an independently typed whole citation marker outside literal argument ranges.
It cannot remove a Source character, alter a quotation, or treat a citation as semantic entailment.

## Current local intake fixture

Use `anthropic-dod-dispute-v2` for the separately locked December deposit. Follow the fixture instructions and provide a fresh state root.

The August `anthropic-dod-dispute-v1` scenario retains its historical lock and suites. The August bytes are currently unavailable for replay. Semantic extraction has its own whole-Document acceptance check.

[December PDF intake fixture](../../.agent/scenarios/anthropic-dod-dispute-v2/README.md)

## Canonical press-release preamble roles

On a tagged page, retain exact source text, bounds, and content order when Docling
disagrees about a standard press-release preamble's roles.
The exact top-level banner and release marker must be unique, with the banner backed by
an authored paragraph and the later marker backed by a tagged row with a
separate, same-line cell to its right. The release marker is layout metadata;
the date and peer remain independent. Bind these roles after the tagged-cell partition,
when interleaved native cells have regained their whole source spans.
A unique, exact, authored name-and-title paragraph before that banner and in
the right-hand masthead remains prose rather than a section heading unless it
owns structural descendants. No other heading or paragraph becomes eligible.
Missing or ambiguous corroboration leaves the native roles unchanged.
This rule does not recognize an entity, attribute a quote, or change a
source range. It preserves the existing Paragraph analysis admission contract.
