"""Offline HanLP SRL adapter over pretokenized Source windows."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from kotekomi_application.predicate_argument_receipt import (
    PredicateArgumentOutput,
    PredicateArgumentUnavailable,
    PredicateRoleInterval,
)

from .correlated_worker_transport import (
    CorrelatedWorkerTransport,
    SubprocessCorrelatedWorkerTransport,
)

HANLP_PACKAGE_VERSION = "2.1.9"
HANLP_TORCH_VERSION = "2.13.0+cu130"
HANLP_TRANSFORMERS_VERSION = "5.8.1"
HANLP_RESPONSE_VERSION = "hanlp_srl_response_v1"
_WORKER = Path(__file__).resolve().parents[4] / "scripts" / "hanlp_srl_worker.py"


def _file_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _manifest(directory: Path) -> dict[str, str]:
    if not directory.is_absolute() or not directory.is_dir():
        raise ValueError("HanLP resources require an existing absolute local directory.")
    return {
        path.relative_to(directory).as_posix(): _file_digest(path)
        for path in sorted(directory.rglob("*"))
        if path.is_file() and not path.name.endswith(".lock")
    }


@dataclass(frozen=True)
class HanlpConfig:
    python_executable: Path
    model_directory: Path
    hf_home: Path
    device: Literal["cpu", "cuda:0"] = "cpu"
    timeout_seconds: float = 120.0
    model_fingerprint: str = field(init=False)
    _resource_manifest: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = field(
        init=False, repr=False
    )

    @property
    def resource_manifest(self) -> dict[str, dict[str, str]]:
        return {key: dict(entries) for key, entries in self._resource_manifest}

    def __post_init__(self) -> None:
        if not self.python_executable.is_absolute():
            raise ValueError("HanLP Python executable must be an absolute path.")
        if self.device not in ("cpu", "cuda:0") or self.timeout_seconds <= 0:
            raise ValueError("Invalid HanLP device or timeout.")
        model = _manifest(self.model_directory)
        cache = _manifest(self.hf_home)
        if not {"config.json", "model.pt", "srl_vocabs.json"}.issubset(model) or not cache:
            raise ValueError(
                "HanLP requires the complete local SRL checkpoint and tokenizer cache."
            )
        manifest = {"model": model, "cache": cache}
        object.__setattr__(
            self,
            "_resource_manifest",
            tuple((key, tuple(sorted(entries.items()))) for key, entries in manifest.items()),
        )
        fingerprint = {
            "resources": manifest,
            "hanlp": HANLP_PACKAGE_VERSION,
            "torch": HANLP_TORCH_VERSION,
            "transformers": HANLP_TRANSFORMERS_VERSION,
            "device": self.device,
            "worker": _file_digest(_WORKER),
        }
        object.__setattr__(
            self,
            "model_fingerprint",
            hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest(),
        )


def _normalization(config: HanlpConfig) -> dict[str, str]:
    value = json.loads((config.model_directory / "config.json").read_text())
    transforms = value["transform"]["transforms"]
    maps = [
        item["mapper"]
        for item in transforms
        if item["classpath"] == "hanlp.common.transform.NormalizeToken"
    ]
    if len(maps) != 1 or not isinstance(maps[0], dict):
        raise ValueError("Pinned HanLP token normalizer is missing or ambiguous.")
    mapping = cast(dict[object, object], maps[0])
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in mapping.items()):
        raise ValueError("Pinned HanLP token normalizer must be a one-token string map.")
    return cast(dict[str, str], mapping)


class HanlpPredicateArgumentAdapter:
    """Return candidate role intervals; Source geometry and semantics remain inward."""

    def __init__(
        self, config: HanlpConfig, *, transport: CorrelatedWorkerTransport | None = None
    ) -> None:
        self.config = config
        self._normalize = _normalization(config)
        self._transport = transport or SubprocessCorrelatedWorkerTransport(
            python_executable=config.python_executable,
            worker_script=_WORKER,
            timeout_seconds=config.timeout_seconds,
        )

    @property
    def model_fingerprint(self) -> str:
        return self.config.model_fingerprint

    def propose(self, windows: tuple[tuple[str, ...], ...]) -> tuple[PredicateArgumentOutput, ...]:
        if not windows or any(
            not window or any(not token for token in window) for window in windows
        ):
            raise ValueError("HanLP requires nonempty pretokenized windows.")
        try:
            response = self._transport.request(
                {
                    "schema_version": "hanlp_srl_request_v1",
                    "model_directory": str(self.config.model_directory),
                    "hf_home": str(self.config.hf_home),
                    "device": self.config.device,
                    "model_fingerprint": self.model_fingerprint,
                    "resource_manifest": self.config.resource_manifest,
                    "windows": [list(window) for window in windows],
                }
            ).payload
            return self._outputs(windows, response)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as error:
            self._transport.discard()
            raise PredicateArgumentUnavailable(
                f"HanLP candidate batch unavailable: {error}"
            ) from error

    def _outputs(
        self, windows: tuple[tuple[str, ...], ...], response: dict[str, object]
    ) -> tuple[PredicateArgumentOutput, ...]:
        if response.get("schema_version") == "hanlp_srl_failure_v1":
            raise RuntimeError(str(response.get("failure", "worker failure")))
        if (
            set(response) != {"schema_version", "model_fingerprint", "token_echo", "frames"}
            or response["schema_version"] != HANLP_RESPONSE_VERSION
            or response["model_fingerprint"] != self.model_fingerprint
        ):
            raise ValueError("HanLP response identity or shape differs from the request.")
        echoes, batches = response["token_echo"], response["frames"]
        if (
            not isinstance(echoes, list)
            or not isinstance(batches, list)
            or len(cast(list[object], echoes)) != len(windows)
            or len(cast(list[object], batches)) != len(windows)
        ):
            raise ValueError("HanLP returned an invalid batch size.")
        results: list[PredicateArgumentOutput] = []
        for window, echo, frames in zip(
            windows, cast(list[object], echoes), cast(list[object], batches), strict=True
        ):
            if (
                not isinstance(echo, list)
                or len(cast(list[object], echo)) != len(window)
                or not all(
                    actual == expected or actual == self._normalize.get(expected, expected)
                    for expected, actual in zip(window, cast(list[object], echo), strict=True)
                )
            ):
                raise ValueError("HanLP token echo is not the submitted token window.")
            if not isinstance(frames, list):
                raise ValueError("HanLP frames must be a list.")
            projected: list[tuple[PredicateRoleInterval, ...]] = []
            for frame in cast(list[object], frames):
                if not isinstance(frame, list):
                    raise ValueError("HanLP frame must be a list.")
                roles: list[PredicateRoleInterval] = []
                for role in cast(list[object], frame):
                    if not isinstance(role, list) or len(cast(list[object], role)) != 4:
                        raise ValueError("HanLP native role shape is invalid.")
                    display, label, start, end = cast(list[object], role)
                    if (
                        not isinstance(display, str)
                        or not isinstance(label, str)
                        or type(start) is not int
                        or type(end) is not int
                        or not 0 <= start < end <= len(window)
                    ):
                        raise ValueError("HanLP native role interval is invalid.")
                    roles.append(
                        PredicateRoleInterval(
                            label=label, start=start, end=end, display_text=display
                        )
                    )
                projected.append(tuple(roles))
            # The pinned one-to-one normalization was checked against the actual echo above.
            results.append(PredicateArgumentOutput(token_echo=window, frames=tuple(projected)))
        return tuple(results)

    def close(self) -> None:
        self._transport.close()
