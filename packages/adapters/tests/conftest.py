"""Report recognized PDF failure classifications for failing Adapter tests."""

from collections.abc import Generator

import pytest
from kotekomi_application.pdf_ingest import PdfProcessingError


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    call: pytest.CallInfo[None],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if report.failed and call.excinfo is not None:
        error = call.excinfo.value
        if isinstance(error, PdfProcessingError):
            report.sections.append(("PDF parser classification", error.classification()))
    return report
