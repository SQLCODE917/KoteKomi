from datetime import UTC, datetime, timedelta

from kotekomi_application.operation_clock import OperationClock

START = datetime(2026, 1, 1, tzinfo=UTC)


def test_operation_clock_handles_repeated_rollback_and_returns_to_wall_time() -> None:
    observed = iter(START + timedelta(seconds=offset) for offset in (0, 2, 1, -1, 4, 8, 9.5))
    monotonic = iter((100.0, 102.0, 103.0, 105.0, 106.0, 107.0, 108.0))
    fallbacks: list[None] = []
    clock = OperationClock(
        read_wall_time=lambda: next(observed),
        read_monotonic=lambda: next(monotonic),
        on_rollback=lambda: fallbacks.append(None),
    )

    assert [clock.now() for _ in range(7)] == [
        START + timedelta(seconds=offset) for offset in (0, 2, 3, 5, 6, 8, 9.5)
    ]
    assert len(fallbacks) == 3


def test_operation_clocks_do_not_share_their_last_sample() -> None:
    observed_at, tick = START, 100.0

    def new_clock(fallbacks: list[None]) -> OperationClock:
        return OperationClock(
            read_wall_time=lambda: observed_at,
            read_monotonic=lambda: tick,
            on_rollback=lambda: fallbacks.append(None),
        )

    ongoing_fallbacks: list[None] = []
    ongoing = new_clock(ongoing_fallbacks)
    assert ongoing.now() == START

    observed_at -= timedelta(seconds=10)
    tick += 2
    new_fallbacks: list[None] = []
    fresh = new_clock(new_fallbacks)
    assert fresh.now() == observed_at
    assert ongoing.now() == START + timedelta(seconds=2)
    assert len(ongoing_fallbacks) == 1
    assert new_fallbacks == []
