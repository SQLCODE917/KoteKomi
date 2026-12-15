# Keep readable text on short PDF pages

## Operator outcome

On [the parent revision](https://github.com/SQLCODE917/KoteKomi/tree/faf55f3fb7a80c8edd03a558f516ef029fbeeb52), three of eight reviewed PDFs lost text before extraction.
Selective OCR blocked two pages and dropped a letter in a degree modifier on another.
The operator needs the original wording and its Source region after reopening the Ledger.
Count exact logical text, including punctuation and modifiers, independently of downstream Assertion quality.

## Decision

The [PDF ingestion contract](2026-07-11-pdf-document-ingestion.md) keeps Docling responsible for the stored text.
Page preflight already measures text, visible image coverage, suspicious glyphs and font metadata.
The Adapter should distinguish a missing Unicode map on standard Latin Type 1 fonts with WinAnsi encoding.
Require every reported font on the page to match, with no embedded font programs or subsets.
Keep the missing map visible in page diagnostics.
The Application Layer can then select embedded text on short, image-free pages with clean, nonempty text.
Keep OCR for unresolved mappings, absent text or damaged characters under the existing rules.
Leave the 64-character boundary in place.
Version the policy in the processor configuration and page accounting so an old result cannot satisfy a new request.

Agreement between readers cannot establish that a custom font was decoded correctly.
Two readers reproduced the same meaningless printable string in the existing TrueType fixture.
Never copy preflight text into the representation or patch individual characters.
Keep extraction models, prompts, QANom at 0.45 and Event review unchanged.

## Page geometry

The embedded path exposed a second failure on the original A4 files.
Poppler reports a width of 595.28 points for the original 595.2756 points.
The earlier 0.001 point tolerance rejected that same page.
Compare Docling dimensions within half of the two-decimal reporting unit, 0.005 points.
Keep the source boxes, page identities, rotation checks and region bounds unchanged.
Reject larger discrepancies.

## Verification and stopping rule

1. Replay the eight original PDF byte streams from the private comparison on both revisions.
   Use isolated Ledgers, reopen the saved bundles and check exact text, page paths, regions and retry.
   Require all five earlier exact results plus the three recoveries.
2. Preserve the mixed scan, malformed TrueType, vector text and blocked Type 3 outcomes.
   Check image-bearing pages, mixed fonts, missing text, damaged glyphs and both sides of the short-page boundary.
3. Freeze the implementation before creating six unfamiliar, single-page short documents.
   Use distinct wording, numbers and punctuation across the three standard Latin font families.
   Compare both revisions against the original strings and keep every failure in the count.
   Require all six to match after reload, with no new OCR bypass on the negative controls.
4. Stop on a missed requirement and report it separately.
   Do not tune on the fresh documents or substitute cases.
   The operator reviews the recovered wording and decides adoption and merge.
