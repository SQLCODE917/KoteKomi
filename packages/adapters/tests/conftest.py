"""Report recognized PDF failure classifications for failing Adapter tests."""

from collections.abc import Generator

import pytest
from kotekomi_application.pdf_ingest import PdfProcessingError

_PDF_FAILURE_CODES = frozenset(
    {
        "pdf_ocr_failure",
        "pdf_parser_failure",
        "pdf_parser_forced_termination",
        "pdf_parser_subprocess_failure",
        "pdf_parser_timeout",
        "pdf_source_tool_failure",
    }
)

# Worker payloads may name arbitrary exception types. Display recognized labels only.
_PDF_FAILURE_TYPES = frozenset(
    {
        "ConnectionError",
        "ConnectError",
        "ConnectTimeout",
        "FileNotFoundError",
        "HfHubHTTPError",
        "ImportError",
        "LocalEntryNotFoundError",
        "ModuleNotFoundError",
        "OfflineModeIsEnabled",
        "OSError",
        "PermissionError",
        "QpdfDecryptionFailure",
        "ReadTimeout",
        "RemoteEntryNotFoundError",
        "RuntimeError",
        "TimeoutExpired",
        "ValueError",
        "WorkerForcedTermination",
        "WorkerProcessFailure",
        "WorkerProtocolError",
        "WorkerRequestTimeout",
    }
)


def _recognized_label(value: object, allowed: frozenset[str]) -> str:
    return value if type(value) is str and value in allowed else "unrecognized"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    call: pytest.CallInfo[None],
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if report.failed and call.excinfo is not None:
        error = call.excinfo.value
        if isinstance(error, PdfProcessingError):
            code = _recognized_label(error.code, _PDF_FAILURE_CODES)
            failure_type = _recognized_label(error.failure_type, _PDF_FAILURE_TYPES)
            retryable = (
                str(error.retryable).lower() if type(error.retryable) is bool else "unrecognized"
            )
            report.sections.append(
                (
                    "PDF parser classification",
                    f"code={code} failure_type={failure_type} retryable={retryable}",
                )
            )
    return report
