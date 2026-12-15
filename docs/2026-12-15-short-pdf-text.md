# Keep readable text on short PDF pages

## Operator outcome

An operator deposits a PDF and opens the saved logical text and Source region.
A short born-digital page can use a standard font without an explicit Unicode map.
Keep the embedded wording when the font and page checks below hold.
Check the stored representation after reopening the Ledger and repeating ingestion.

## Page selection

The [PDF ingestion contract](2026-07-11-pdf-document-ingestion.md) keeps Docling responsible for the stored text.
The Adapter reads page geometry, font metadata, image coverage and glyph metrics during preflight.
It records a specific missing-map warning when all font rows identify standard Latin Type 1 fonts using WinAnsi.
Exclude embedded fonts and font subsets.
Exclude Symbol and ZapfDingbats, custom encodings and mixed unsupported inventories.

The Application Layer selects embedded text for this short-page case only with nonempty text, no images and no glyph issues.
Keep OCR for unresolved short-page mappings, absent text and damaged characters under the existing rules.
Keep the 64-character boundary.
Keep page selection versioned in the processor configuration and terminal page accounting.
Never copy preflight text into the representation or patch individual characters.

## Layout and evidence

Poppler prints page boxes to two decimal places.
Compare Docling dimensions within half of that reporting unit, 0.005 points.
Keep the source boxes, page identities, rotation checks and region bounds unchanged.
Reject larger discrepancies.

On this newly eligible single-page path, preserve paragraph review for a sole multiword heading ending in a period.
A standalone title ending in a period may also become a reviewable paragraph.
Preserve headings in structured documents, furniture and tables.
The operator still reviews proposed meaning.

## Verification

Run the [short PDF checks](CHECK_PLAN.md#31-short-pdf-text).
Use the generated A4 example to verify exact wording and region retention without OCR artifacts.
Keep the mixed scan, malformed TrueType, vector text and blocked Type 3 outcomes.
Check image-bearing pages, mixed fonts, missing text, damaged glyphs and both sides of the short-page boundary.
Test unfamiliar short documents after freezing the implementation.
The operator decides acceptance and merge.
