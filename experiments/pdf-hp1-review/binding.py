"""Bind the public witness to one provisioned capture's persisted identities."""

from hashlib import sha256

BASE = "82b8d63c0dc30e975ba42a09149285dfdce8b301"
PDF_SHA = "510e8700c0afde7206599f9d0ebd8374b1034204f02e36066aec57d8054b43b7"
SOURCE = "src_ff36633b67d9dada43df8b2a"
DOCUMENT = "doc_533df93ba3fd3c5053cb7ce7"
PARAGRAPH_SHA = "cf7622a22eb778cb34b5d36c56d92ddcdb52eed7bb1a51e0085a0c7cc595ceb2"
START, END, WITNESS = 1613, 1798, "HealthyJoCo"


class BindingError(ValueError):
    """A closed code for a failed source or representation check."""


def source_witness(ledger, archive):
    from kotekomi_application.representation_identity import deterministic_representation_id

    document = ledger.get_document(DOCUMENT)
    source = ledger.get_source(SOURCE)
    blob_id = "blb_" + PDF_SHA
    captures = ledger.list_source_captures()
    if (
        source is None
        or source.id != SOURCE
        or document is None
        or document.id != DOCUMENT
        or document.source_id != SOURCE
        or document.content_sha256 != PDF_SHA
        or len(captures) != 1
        or captures[0].source_id != SOURCE
        or captures[0].blob_id != blob_id
    ):
        raise BindingError("source_identity")
    blob = ledger.get_raw_blob(blob_id)
    if (
        blob is None
        or blob.digest != PDF_SHA
        or sha256(archive.read_raw_source(blob_id)).hexdigest() != PDF_SHA
    ):
        raise BindingError("archive_pdf_digest")

    representations = ledger.list_document_representations()
    if len(representations) != 1:
        raise BindingError("representation_count")
    representation = representations[0]
    task = ledger.get_processing_task_fingerprint(representation.processing_task_fingerprint_id)
    bundle = ledger.get_document_representation_bundle(representation.id)
    if (
        task is None
        or bundle is None
        or bundle.representation != representation
        or representation.document_id != DOCUMENT
        or representation.input_blob_digest != PDF_SHA
        or task.input_document_id != DOCUMENT
        or task.input_blob_id != blob_id
        or task.input_digest != PDF_SHA
        or task.task_kind != "pdf_document_representation"
        or task.build_identity.source_revision != BASE
        or task.processor_name != representation.parser_name
        or task.processor_version != representation.parser_version
        or task.processor_config_digest != representation.parser_config_digest
        or representation.id != deterministic_representation_id(task.id)
    ):
        raise BindingError("representation_identity")
    candidates = [
        node
        for node in bundle.nodes
        if node.node_type == "paragraph" and (node.start_char, node.end_char) == (START, END)
    ]
    if len(candidates) != 1 or candidates[0].representation_id != representation.id:
        raise BindingError("paragraph_identity")
    node = candidates[0]
    views = [view for view in bundle.text_views if view.id == node.text_view_id]
    if (
        len(views) != 1
        or views[0].representation_id != representation.id
        or views[0].kind.value != "logical"
    ):
        raise BindingError("text_view_identity")
    view = views[0]
    text = view.text[START:END]
    if (
        sha256(text.encode()).hexdigest() != PARAGRAPH_SHA
        or view.text[START : START + len(WITNESS)] != WITNESS
    ):
        raise BindingError("paragraph_bytes")
    return {
        "source_id": SOURCE,
        "document_id": DOCUMENT,
        "pdf_sha256": PDF_SHA,
        "representation_id": representation.id,
        "node_id": node.id,
        "text_view_id": view.id,
        "paragraph_range": [START, END],
        "paragraph_sha256": PARAGRAPH_SHA,
        "range": [START, START + len(WITNESS)],
        "text": WITNESS,
    }, text
