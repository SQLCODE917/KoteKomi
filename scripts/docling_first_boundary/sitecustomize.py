"""Activate the observer in the real PDF test worker only."""

import json
import os
from pathlib import Path

if os.environ.get("KOTEKOMI_DOCLING_WORKER") == "1" and os.environ.get("KOTEKOMI_PUBLIC_BOUNDARY_DIR"):
    try:
        from observer import install

        install()
    except Exception as error:
        output = Path(os.environ["KOTEKOMI_PUBLIC_BOUNDARY_DIR"])
        (output / f"observer-init-{os.getpid()}.json").write_text(
            json.dumps({"error": type(error).__name__}) + "\n", encoding="utf-8"
        )
