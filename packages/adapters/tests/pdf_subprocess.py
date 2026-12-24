"""Keep Docling fault injection out of the shared pytest process."""

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

_ISOLATED_TEST = "KOTEKOMI_ISOLATED_PDF_TEST"


def run_pdf_test_in_subprocess(
    test_file: str, test: Callable[..., None], *, parameter: str | None = None
) -> bool:
    node_id = f"{Path(test_file).resolve()}::{test.__name__}"
    if parameter is not None:
        node_id += f"[{parameter}]"
    if os.environ.get(_ISOLATED_TEST) == node_id:
        return False

    env = {**os.environ, _ISOLATED_TEST: node_id}
    env.pop("PYTEST_CURRENT_TEST", None)
    result = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-s", "-q", node_id],
        env=env,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=300,
    )
    print(result.stdout, end="")
    assert result.returncode == 0, result.stdout
    return True
