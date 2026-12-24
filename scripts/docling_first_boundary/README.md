# Disposable Docling first-boundary diagnostic

This branch is for one authorized push to diagnostic/docling-first-boundary-dec24 in SQLCODE917/KoteKomi. It must never be merged. The only push-triggered job is Docling boundary evidence (disposable). It runs on branch creation, ignores reruns, and emits no production verification status. Both product checkouts in the job are detached and fixed to their exact release evidence.

## Artifact

The Actions artifact docling-first-boundary-public-fixtures retains seven days of evidence for the generated mixed OCR fixture and NIST SRM 2259 only. The profile runner rejects other source hashes. The real, unmodified pytest nodes launch the real parser worker. The observer records each allowed request without supplying decoded text, model output, or a result. Raw PDF files and model weights are absent from the artifact.

- runner.txt records the shared runner and CPU. baseline/profile.json and adoption/profile.json record exact revisions, fixture hashes, Python patch, wheel identities, native decoder digest, and PDF tools.
- Each fixture preserves pytest.log and pytest.exit, and one trace-PID-NNN.json per observed parser request. Trace schema version 1 contains source and working hashes, effective configuration and backend identities, decoder lines and boxes, raster shape and pixel digest, raw and assigned layout clusters, native grid and fragment inputs, final logical text, regions, tables and continuation, and observation errors. The trace names actual resolved model revisions and Python-observed asset file opens. It does not claim to trace every native file read.
- comparison.json has schema version 1 and records actual pytest exit codes, selected trace, differences, and the first **observed** missing expected stage when the baseline has the expected final result and adoption loses it. Raster and clustering differences are observations. They do not by themselves establish why a result disappeared. Read the raw trace and pytest log together. Incomplete evidence fails the comparison and stays available.

The coordinator should preserve the artifact and logs, then delete only the disposable branch. Do not update the #96 or #97 refs or merge this workflow. The three job checkouts and provisioned assets are ephemeral runner state. This branch does not repair either product regression.
