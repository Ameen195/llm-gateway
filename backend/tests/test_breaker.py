import pytest

from app.services.breaker import CircuitBreaker


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def breaker(clock: Clock) -> CircuitBreaker:
    return CircuitBreaker(clock=clock)


def call(breaker: CircuitBreaker, *, works: bool) -> bool:
    """Make a call if the breaker lets us. False if it does not."""
    with breaker.enter() as permit:
        if permit.allowed:
            permit.succeeded() if works else permit.failed()
        return permit.allowed


def fail(breaker: CircuitBreaker, times: int) -> None:
    for _ in range(times):
        assert call(breaker, works=False)


def test_opens_after_five_failures(breaker: CircuitBreaker) -> None:
    fail(breaker, 4)
    assert not breaker.is_open
    fail(breaker, 1)
    assert breaker.is_open
    assert not call(breaker, works=True)
    assert breaker.retry_after == 30


def test_needs_the_failures_close_together(breaker: CircuitBreaker, clock: Clock) -> None:
    fail(breaker, 4)
    clock.now = 31
    fail(breaker, 4)
    assert not breaker.is_open
    fail(breaker, 1)
    assert breaker.is_open


def test_stays_closed_while_most_calls_work(breaker: CircuitBreaker) -> None:
    for _ in range(6):
        call(breaker, works=True)
    fail(breaker, 5)  # 5 of 11
    assert not breaker.is_open
    fail(breaker, 1)  # 6 of 12
    assert breaker.is_open


def test_one_successful_trial_closes_it(breaker: CircuitBreaker, clock: Clock) -> None:
    fail(breaker, 5)
    clock.now = 29.9
    assert not call(breaker, works=True)
    clock.now = 30
    assert call(breaker, works=True)
    assert not breaker.is_open
    fail(breaker, 4)  # Earlier failures are forgotten.
    assert not breaker.is_open


def test_only_one_trial_at_a_time(breaker: CircuitBreaker, clock: Clock) -> None:
    fail(breaker, 5)
    clock.now = 30
    with breaker.enter() as trial:
        assert trial.allowed
        assert not call(breaker, works=True)
        assert not call(breaker, works=True)
        trial.succeeded()
    assert call(breaker, works=True)


def test_each_failed_trial_doubles_the_wait_up_to_a_limit(
    breaker: CircuitBreaker, clock: Clock
) -> None:
    fail(breaker, 5)
    waits = []
    for _ in range(6):
        waits.append(breaker.retry_after)
        clock.now += breaker.retry_after
        fail(breaker, 1)
    assert waits == [30, 60, 120, 240, 300, 300]
    clock.now += 300
    call(breaker, works=True)
    fail(breaker, 5)
    assert breaker.retry_after == 30  # A recovery starts the count again.


@pytest.mark.parametrize("ending", [None, RuntimeError, KeyboardInterrupt])
def test_a_trial_without_a_result_does_not_leave_it_stuck(
    breaker: CircuitBreaker, clock: Clock, ending: type[BaseException] | None
) -> None:
    fail(breaker, 5)
    clock.now = 30

    def leave() -> None:
        with breaker.enter() as trial:
            assert trial.allowed
            if ending:
                raise ending

    if ending:
        with pytest.raises(ending):
            leave()
    else:
        leave()
    assert breaker.is_open  # We learned nothing, so it has not recovered,
    assert call(breaker, works=True)  # but the next request may try.
    assert not breaker.is_open


def test_late_results_from_before_it_opened_change_nothing(
    breaker: CircuitBreaker, clock: Clock
) -> None:
    with breaker.enter() as slow, breaker.enter() as slower:
        fail(breaker, 5)
        slow.succeeded()
        assert breaker.is_open
        clock.now = 30
        with breaker.enter() as trial:
            slower.failed()
            breaker.record(False)  # A stream that broke halfway.
            assert not call(breaker, works=True)  # The trial is still the one that counts.
            trial.succeeded()
    assert not breaker.is_open
