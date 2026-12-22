"""Opt-in diagnostics at the exact token measurement boundary."""

from __future__ import annotations

import hashlib
import json
import logging
from asyncio import CancelledError
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter_ns
from typing import Literal

type TokenMeasurementPurpose = Literal[
    "direct",
    "planning_candidate",
    "planning_fit",
    "planning_empty",
    "manifest_verification",
    "admission",
    "generation_recheck",
]

LOGGER = logging.getLogger("kotekomi.token_measurement")
_purpose: ContextVar[TokenMeasurementPurpose] = ContextVar(
    "token_measurement_purpose", default="direct"
)


@contextmanager
def token_measurement_purpose(purpose: TokenMeasurementPurpose) -> Generator[None]:
    context = _purpose.set(purpose)
    try:
        yield
    finally:
        _purpose.reset(context)


def observe_token_measurement(
    count: Callable[[], int],
    *,
    runtime: str,
    scope: str,
    model_instance: str,
    tokenizer_id: str,
    format_identity: str,
    logical_digest: str,
    measured_digest: str,
    cache: Literal["hit", "miss", "uncached"],
) -> int:
    """Record exact identities and timing without retaining either input."""
    if not LOGGER.isEnabledFor(logging.DEBUG):
        return count()

    started = perf_counter_ns()
    status = "failed"
    tokens: int | None = None
    try:
        tokens = count()
        status = "measured"
        return tokens
    except (CancelledError, KeyboardInterrupt):
        status = "cancelled"
        raise
    finally:
        LOGGER.debug(
            "%s",
            json.dumps(
                {
                    "record": "token_measurement_v1",
                    "purpose": _purpose.get(),
                    "runtime": runtime,
                    "scope": scope,
                    "model_sha256": hashlib.sha256(model_instance.encode()).hexdigest(),
                    "tokenizer_sha256": hashlib.sha256(tokenizer_id.encode()).hexdigest(),
                    "format_identity": format_identity,
                    "logical_input_sha256": logical_digest,
                    "measured_input_sha256": measured_digest,
                    "cache": cache,
                    "status": status,
                    "tokens": tokens,
                    "elapsed_us": (perf_counter_ns() - started) // 1000,
                },
                sort_keys=True,
            ),
        )
