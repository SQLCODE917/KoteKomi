# Controlled native Docling fonts

A branch-creation push of this disposable diagnostic triggers one hosted job.
Keep the diagnostic out of merge queues. It checks out the unchanged adoption
revision, prepares its frozen environment and verifies the pinned Docling assets.

Both arms run offline under separate private mount and network namespaces, use
the same empty HOME and XDG data directory, and execute the same two public PDF
regressions. The ordinary arm sees the runner font inventory. The isolated arm
mounts only the two byte-verified DejaVu faces under /usr/share/fonts and an
empty directory under /usr/local/share/fonts if it exists. Both bind mounts
are read-only. They disappear when the namespace closes.

The comparison.json artifact qualifies the result only if the original hosted
faces and failures reproduce, source and native inputs match, the resolver
selects the byte-verified faces, both page rasters match the passing local native
rasters, and both unchanged regressions pass. A failing gate preserves both
receipts and their pytest logs.

No font binary, raw native log, image, or user PDF is uploaded. Save the artifact
before deleting the disposable branch.
