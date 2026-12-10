"""The etiquette gate: request spacing and the rolling-window budget, across processes."""

import sqlite3
import subprocess
import sys
from datetime import UTC, datetime

import pytest

from osrs_lookup.cache import Cache
from osrs_lookup.errors import EXIT_BUDGET_EXHAUSTED, BudgetExhaustedError
from osrs_lookup.etiquette import Gate
from tests.conftest import Clock, make_settings

WINDOW = 15 * 60

# A child process takes one slot, waits for it, and prints "<granted slot>,<time sent>".
ONE_SLOT = """
import sys, time
from osrs_lookup.cache import Cache
from osrs_lookup.config import Settings
from osrs_lookup.etiquette import Gate
path = sys.argv[1]
cache = Cache(path)
gate = Gate(cache, Settings(user_agent="child", cache_path=path, max_requests=100))
admission = gate.admit()
gate.wait(admission)
print(f"{admission.starts_at},{time.time()}")
"""


def build(tmp_path, clock: Clock | None = None, **overrides) -> tuple[Gate, Cache, Clock]:
    tick = clock or Clock()
    cache = Cache(tmp_path / "cache.db")
    settings = make_settings(tmp_path / "cache.db", **overrides)
    return Gate(cache, settings, clock=tick, sleep=tick.advance), cache, tick


def test_third_uncached_request_over_a_budget_of_two_trips(tmp_path) -> None:
    gate, _, clock = build(tmp_path, max_requests=2)
    first_at = clock()
    gate.admit()
    clock.advance(1)
    gate.admit()
    clock.advance(1)

    with pytest.raises(BudgetExhaustedError) as excinfo:
        gate.admit()

    error = excinfo.value
    assert error.exit_code == EXIT_BUDGET_EXHAUSTED
    assert error.retryable is False
    assert error.reset_at == datetime.fromtimestamp(first_at + WINDOW, tz=UTC)
    assert error.recovery is not None and "Cached answers are still served" in error.recovery


def test_recovery_is_waiting_for_the_window_to_reset(tmp_path) -> None:
    gate, _, clock = build(tmp_path, max_requests=2)
    gate.admit()
    clock.advance(1)
    gate.admit()
    clock.advance(1)
    with pytest.raises(BudgetExhaustedError):
        gate.admit()

    clock.advance(WINDOW)
    gate.admit()  # the window has emptied

    assert gate.status().used == 1


def test_the_window_rolls_it_does_not_start_over(tmp_path) -> None:
    gate, _, clock = build(tmp_path, max_requests=2)
    start = clock()
    gate.admit()
    clock.advance(800)
    gate.admit()
    clock.advance(99)  # 899 seconds in: both requests are still inside the window
    with pytest.raises(BudgetExhaustedError) as excinfo:
        gate.admit()
    assert excinfo.value.reset_at == datetime.fromtimestamp(start + WINDOW, tz=UTC)

    clock.advance(2)  # 901 seconds in: the first request has left the window
    gate.admit()
    with pytest.raises(BudgetExhaustedError) as excinfo:
        gate.admit()
    assert excinfo.value.reset_at == datetime.fromtimestamp(start + 800 + WINDOW, tz=UTC)


def test_old_requests_are_pruned_and_not_counted_forever(tmp_path) -> None:
    gate, cache, clock = build(tmp_path, max_requests=50)
    for _ in range(10):
        gate.admit()
        clock.advance(1)
    clock.advance(WINDOW + 60)
    gate.admit()

    with sqlite3.connect(cache.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM budget").fetchone()[0] == 1


def test_budget_sessions_are_isolated(tmp_path) -> None:
    path = tmp_path / "cache.db"
    cache = Cache(path)
    clock = Clock()
    ci = Gate(cache, make_settings(path, max_requests=1, session="ci"), clock=clock)
    interactive = Gate(
        cache, make_settings(path, max_requests=1, session="interactive"), clock=clock
    )
    clock.advance(1)

    ci.admit()
    with pytest.raises(BudgetExhaustedError):
        ci.admit()
    interactive.admit()  # the other session has its own budget

    with pytest.raises(BudgetExhaustedError):
        interactive.admit()


def test_admissions_reserve_slots_at_least_one_second_apart(tmp_path) -> None:
    gate, _, clock = build(tmp_path)
    start = clock()

    admissions = [gate.admit() for _ in range(5)]

    assert [round(a.starts_at - start, 3) for a in admissions] == [0.0, 1.0, 2.0, 3.0, 4.0]
    assert [round(a.wait_seconds, 3) for a in admissions] == [0.0, 1.0, 2.0, 3.0, 4.0]
    for admission in admissions:
        gate.wait(admission)


def test_two_callers_sharing_the_cache_take_alternate_slots(tmp_path) -> None:
    """Two gates on one cache file stand in for two processes or two threads."""
    clock = Clock()
    cache = Cache(tmp_path / "cache.db")
    settings = make_settings(tmp_path / "cache.db")
    first = Gate(cache, settings, clock=clock)
    second = Gate(cache, settings, clock=clock)

    starts = [g.admit().starts_at for g in (first, second, first, second)]

    assert [round(value - clock(), 3) for value in starts] == [0.0, 1.0, 2.0, 3.0]


def test_rate_floor_is_never_below_half_a_second(tmp_path) -> None:
    gate, _, clock = build(tmp_path, min_interval=0.1)

    starts = [gate.admit().starts_at for _ in range(3)]

    assert [round(value - clock(), 3) for value in starts] == [0.0, 0.5, 1.0]


def test_a_spent_budget_does_not_delay_other_callers(tmp_path) -> None:
    gate, _, clock = build(tmp_path, max_requests=1)
    gate.admit()
    clock.advance(60)
    with pytest.raises(BudgetExhaustedError):
        gate.admit()

    with pytest.raises(BudgetExhaustedError):
        gate.admit()  # a second refusal reserves nothing

    clock.advance(WINDOW)
    assert gate.admit().wait_seconds == 0.0


def test_budget_status(tmp_path) -> None:
    gate, _, clock = build(tmp_path, max_requests=3)
    start = clock()
    gate.admit()
    clock.advance(1)
    gate.admit()

    status = gate.status()

    assert (status.used, status.limit, status.remaining) == (2, 3, 1)
    assert status.window_seconds == WINDOW
    assert status.window_reset_at == datetime.fromtimestamp(start + WINDOW, tz=UTC)
    assert status.upstream_requests_total == 2


def test_zero_budget_refuses_every_request(tmp_path) -> None:
    gate, _, _ = build(tmp_path, max_requests=0)
    with pytest.raises(BudgetExhaustedError) as excinfo:
        gate.admit()
    assert excinfo.value.reset_at is None
    assert excinfo.value.retryable is False


def test_concurrent_processes_are_serialized_through_the_cache_file(tmp_path) -> None:
    """The cross-process proof: four processes started together send at least one second apart."""
    path = str(tmp_path / "cache.db")
    Cache(path).close()  # create the file once so the children only contend for slots

    children = [
        subprocess.Popen(
            [sys.executable, "-c", ONE_SLOT, path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(4)
    ]
    try:
        reported = []
        for child in children:
            stdout, stderr = child.communicate(timeout=60)
            assert child.returncode == 0, stderr
            reported.append(stdout.strip())
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()

    assert (
        len(reported) == 4
    )  # Each child reports the slot it was granted and the time it actually sent.
    # Slot times prove the spacing; the send time proves the child waited for its slot.
    granted, sent = zip(*[map(float, line.split(",")) for line in reported], strict=False)
    ordered_slots = sorted(granted)
    slot_gaps = [
        later - earlier for earlier, later in zip(ordered_slots, ordered_slots[1:], strict=False)
    ]
    assert min(slot_gaps) >= 0.999, f"slots were not spaced one second apart: {ordered_slots}"
    assert len(set(granted)) == 4, "two processes were granted the same slot"
    # Tolerance covers clock resolution: the wait and the check use the same wall clock.
    late_sends = [
        (start, send) for start, send in zip(granted, sent, strict=False) if send < start - 0.05
    ]
    assert late_sends == [], f"a process sent before its granted slot: {late_sends}"
