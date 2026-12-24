"""The only source bytes permitted in this disposable diagnostic."""

PUBLIC = {
    "mixed": (
        "packages/adapters/tests/fixtures/pdf/mixed/mixed_born_digital_scan_v1.pdf",
        "236492169fa4dcdd0ca95e59f1ceaba26ad948f74cea3d74556c34bdd1d8a2e9",
        "packages/adapters/tests/test_docling_pdf_ocr.py::test_generated_mixed_pdf_selectively_ocrs_one_page_and_replays_after_restart",
    ),
    "nist": (
        "packages/adapters/tests/fixtures/pdf/tables/nist-srm-2259-certificate.pdf",
        "f3dcad66dcba49e3cd17215abe5fa1e350303073ae8480506d9aba95a51ca5cd",
        "packages/adapters/tests/test_docling_pdf_tables.py::test_nist_table_continuation_is_one_logical_table_with_three_page_fragments",
    ),
}
