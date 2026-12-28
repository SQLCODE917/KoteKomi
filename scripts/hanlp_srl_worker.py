"""Offline, isolated HanLP worker. No package or model downloads."""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any, cast

_model: Any = None
_identity: tuple[str, str, str, str] | None = None


def _verify_resources(directory: Path, manifest: dict[str, str]) -> None:
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError("HanLP local resource directory is unavailable.")
    current = {
        file.relative_to(directory).as_posix()
        for file in directory.rglob("*")
        if file.is_file() and not file.name.endswith(".lock")
    }
    if current != set(manifest):
        raise ValueError("HanLP resource inventory changed before load.")
    for name, expected in manifest.items():
        with (directory / name).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError("HanLP resource digest changed before load.")


def process_request(request: dict[str, Any]) -> dict[str, object]:
    global _model, _identity
    if request.get("schema_version") != "hanlp_srl_request_v1":
        raise ValueError("Unsupported HanLP worker request.")
    model_path = Path(request["model_directory"])
    cache = Path(request["hf_home"])
    device = request["device"]
    fingerprint = request["model_fingerprint"]
    windows = request["windows"]
    if device not in ("cpu", "cuda:0") or not isinstance(windows, list) or not windows:
        raise ValueError("Invalid HanLP pretokenized batch or device.")
    if not all(
        isinstance(row, list)
        and bool(cast(list[object], row))
        and all(isinstance(token, str) and token for token in cast(list[object], row))
        for row in cast(list[object], windows)
    ):
        raise ValueError("Expected nonempty windows of Source tokens.")
    identity = (str(model_path), str(cache), device, fingerprint)
    if _model is None:
        manifest = request["resource_manifest"]
        _verify_resources(model_path, manifest["model"])
        _verify_resources(cache, manifest["cache"])
        worker = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        expected = hashlib.sha256(
            json.dumps(
                {
                    "resources": manifest,
                    "hanlp": "2.1.9",
                    "torch": "2.13.0+cu130",
                    "transformers": "5.8.1",
                    "device": device,
                    "worker": worker,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        if expected != fingerprint:
            raise ValueError("HanLP resource manifest does not match the pinned model fingerprint.")
        os.environ.update(
            HF_HOME=str(cache),
            HF_HUB_CACHE=str(cache / "hub"),
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
            HANLP_HOME=str(cache / "hanlp"),
        )
        with contextlib.redirect_stdout(sys.stderr):
            hanlp = importlib.import_module("hanlp")
            torch = importlib.import_module("torch")
            transformers = importlib.import_module("transformers")
            if (hanlp.__version__, torch.__version__, transformers.__version__) != (
                "2.1.9",
                "2.13.0+cu130",
                "5.8.1",
            ):
                raise ValueError("HanLP worker dependency version differs from the pinned runtime.")
            _model = hanlp.load(str(model_path), devices=0 if device == "cuda:0" else -1)
        _identity = identity
    elif identity != _identity:
        raise ValueError("A running HanLP worker cannot change model identity.")
    with contextlib.redirect_stdout(sys.stderr):
        result = _model(windows, tasks="srl", skip_tasks="tok*")
    return {
        "schema_version": "hanlp_srl_response_v1",
        "model_fingerprint": fingerprint,
        "token_echo": result["tok"],
        "frames": result["srl"],
    }


def main() -> int:
    for line in sys.stdin:
        request_id = "rwr_" + "0" * 32
        try:
            exchange = json.loads(line)
            if exchange["schema_version"] != "model_worker_exchange_v1":
                raise ValueError("Unsupported worker exchange.")
            request_id = exchange["request_id"]
            output = process_request(exchange["payload"])
        except Exception as error:  # noqa: BLE001 - isolated dependency boundary
            output = {"schema_version": "hanlp_srl_failure_v1", "failure": str(error)}
        print(
            json.dumps(
                {
                    "schema_version": "model_worker_exchange_v1",
                    "request_id": request_id,
                    "payload": output,
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
