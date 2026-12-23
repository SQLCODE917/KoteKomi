"""Own paired wall-clock timestamps and monotonic elapsed time for ModelRuns."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol, Self

from kotekomi_domain.models import JsonValue

LOGGER = logging.getLogger(__name__)


class ModelRunClock(Protocol):
    def now(self) -> datetime: ...

    def monotonic_seconds(self) -> float: ...


class UtcModelRunClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic_seconds(self) -> float:
        return time.monotonic()


@dataclass(frozen=True)
class ModelRunTiming:
    started_at: datetime
    _monotonic_started: float
    _clock: ModelRunClock

    @classmethod
    def start(cls, clock: ModelRunClock | None = None) -> Self:
        clock = UtcModelRunClock() if clock is None else clock
        return cls(clock.now(), clock.monotonic_seconds(), clock)

    def finish(
        self, deadline_milliseconds: int, first_response_event_milliseconds: int | None = None
    ) -> tuple[datetime, dict[str, JsonValue]]:
        observed_completed_at = self._clock.now()
        elapsed_seconds = self._clock.monotonic_seconds() - self._monotonic_started
        if elapsed_seconds < 0:
            raise ValueError("Model run monotonic clock moved backwards.")
        elapsed_milliseconds = round(elapsed_seconds * 1000)
        if (
            first_response_event_milliseconds is not None
            and first_response_event_milliseconds > elapsed_milliseconds
        ):
            raise ValueError("Model response event cannot occur after task completion.")
        diagnostics: dict[str, JsonValue] = {
            "elapsed_milliseconds": elapsed_milliseconds,
            "deadline_milliseconds": deadline_milliseconds,
            "first_response_event_milliseconds": first_response_event_milliseconds,
        }
        if observed_completed_at >= self.started_at:
            return observed_completed_at, diagnostics
        diagnostics["observed_wall_completed_at"] = observed_completed_at.isoformat()
        LOGGER.warning(
            "ModelRun wall clock moved backwards. Completion time uses monotonic elapsed time."
        )
        return self.started_at + timedelta(milliseconds=elapsed_milliseconds), diagnostics
