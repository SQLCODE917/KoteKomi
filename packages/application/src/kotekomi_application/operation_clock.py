"""Read ordered wall-clock timestamps within one operation."""

from collections.abc import Callable
from datetime import datetime, timedelta


class OperationClock:
    """Use elapsed time after the last emitted timestamp when the wall clock regresses."""

    def __init__(
        self,
        *,
        read_wall_time: Callable[[], datetime],
        read_monotonic: Callable[[], float],
        on_rollback: Callable[[], None],
    ) -> None:
        self._read_wall_time = read_wall_time
        self._read_monotonic = read_monotonic
        self._on_rollback = on_rollback
        self._last_sample: tuple[datetime, float] | None = None

    def now(self) -> datetime:
        observed_at = self._read_wall_time()
        monotonic_at = self._read_monotonic()
        last_sample = self._last_sample
        if last_sample is not None and observed_at < last_sample[0]:
            previous_at, previous_monotonic = last_sample
            observed_at = previous_at + timedelta(seconds=monotonic_at - previous_monotonic)
            self._on_rollback()
        self._last_sample = observed_at, monotonic_at
        return observed_at
