# Docling native font diagnostic

Use this disposable branch for one branch-creation push. Keep it out of merge
queues. The workflow checks out the unchanged Docling adoption revision and
renders physical page 3 of two hash-pinned public PDF fixtures. It runs without
network access after dependency setup and never loads a layout model.

Compare each receipt's source, working bytes, package, native binary, decoder,
and drawing-instruction identities with the local counterpart. Then compare the
selected font basename, face index, and file digest before comparing RGB raster
hashes. A different font on a different host is evidence for a candidate cause.
A controlled replay with equal font inputs is needed to verify causality.

The native log is parsed inside a temporary directory and stays out of the
artifact. The artifact has no rendered images, text cells, font bytes, or
absolute font paths. Delete the disposable branch after the receipt is retained.
