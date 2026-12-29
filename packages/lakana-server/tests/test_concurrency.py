"""The thread-safe limiter of JSON result pages: a few per process, one per principal."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from types import TracebackType
from typing import Literal

import pytest

from lakana_core.auth import BoundTask, PrincipalRef, TaskScope
from lakana_core.models import PrincipalType
from lakana_server.concurrency import (
    OPEN_RESULT_FILES_PER_PRINCIPAL,
    ThreadSafeConcurrencyLimiter,
    fair_slots,
    take_slot,
)
from lakana_server.errors import AppendConcurrencyLimitError

_A, _B, _C, _D, _E = (uuid.uuid4() for _ in range(5))


def _take(limiter: ThreadSafeConcurrencyLimiter, principal: PrincipalRef) -> Callable[[], None]:
    """Take an upload slot as an account.

    Parameters
    ----------
    limiter
        The limiter.
    principal
        The account, or one of its tasks.

    Returns
    -------
    Callable
        Gives the slot back.
    """
    return take_slot(
        limiter,
        principal,
        AppendConcurrencyLimitError,
        what="upload",
        full="All slots are taken.",
    )


def _task(account: uuid.UUID) -> PrincipalRef:
    """Build the identity of a running task.

    Parameters
    ----------
    account
        The account it runs as.

    Returns
    -------
    PrincipalRef
        The identity a token of the worker gives.
    """
    bound = BoundTask(uuid.uuid4(), 1, "gold.orders", (), ())
    scope = TaskScope("dev", ["gold.orders"], uuid.uuid4(), bound)
    return PrincipalRef(account, "ada", PrincipalType.USER, task_scope=scope)


def race(
    lim: ThreadSafeConcurrencyLimiter, keys: list[uuid.UUID]
) -> list[Literal["own", "all"] | None]:
    """Let one thread per key ask for a slot at the same moment.

    Parameters
    ----------
    lim
        The limiter.
    keys
        One key per thread.

    Returns
    -------
    list
        Each thread's answer, in the order of `keys`.
    """
    barrier = threading.Barrier(len(keys))
    results: list[Literal["own", "all"] | None] = [None] * len(keys)

    def ask(index: int) -> None:
        barrier.wait()
        results[index] = lim.try_acquire(keys[index])

    threads = [threading.Thread(target=ask, args=(i,)) for i in range(len(keys))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


class RecordingLock:
    """A `threading.Lock` that counts how often it is entered."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.entered = 0

    def __enter__(self) -> bool:
        """Take the lock and count it.

        Returns
        -------
        bool
            What the wrapped lock's `__enter__` returns.
        """
        self.entered += 1
        return self._lock.__enter__()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Release the lock.

        Parameters
        ----------
        exc_type
            The exception's type, if one is propagating.
        exc
            The exception, if one is propagating.
        tb
            Its traceback.
        """
        self._lock.__exit__(exc_type, exc, tb)


def test_one_principal_cannot_hold_every_json_slot() -> None:
    lim = ThreadSafeConcurrencyLimiter(4, 1)
    assert lim.try_acquire(_A) is None
    assert lim.try_acquire(_A) == "own"
    assert [lim.try_acquire(k) for k in (_B, _C, _D)] == [None, None, None]
    assert lim.try_acquire(_E) == "all"
    lim.release(_A)
    assert lim.try_acquire(_E) is None


def test_a_released_key_leaves_no_count_behind() -> None:
    lim = ThreadSafeConcurrencyLimiter(4, 2)
    assert [lim.try_acquire(_A), lim.try_acquire(_A)] == [None, None]
    lim.release(_A)
    lim.release(_A)
    assert lim._per_key == {}
    assert [lim.try_acquire(_A), lim.try_acquire(_A), lim.try_acquire(_A)] == [None, None, "own"]


def test_a_limiter_without_a_total_caps_only_each_key() -> None:
    lim = ThreadSafeConcurrencyLimiter(None, OPEN_RESULT_FILES_PER_PRINCIPAL)
    keys = [uuid.uuid4() for _ in range(50)]
    assert [lim.try_acquire(k) for k in keys for _ in range(2)] == [None] * 100
    assert [lim.try_acquire(k) for k in keys] == ["own"] * 50


def test_eight_threads_at_one_barrier_get_exactly_four_slots() -> None:
    lim = ThreadSafeConcurrencyLimiter(4, 1)
    keys = [uuid.uuid4() for _ in range(8)]
    for _ in range(200):
        results = race(lim, keys)
        assert sorted(map(str, results)) == ["None"] * 4 + ["all"] * 4
        for key, result in zip(keys, results, strict=True):
            if result is None:
                lim.release(key)
    assert [lim.try_acquire(k) for k in keys[:4]] == [None] * 4


def test_every_acquire_and_release_holds_the_lock() -> None:
    lim = ThreadSafeConcurrencyLimiter(4, 1)
    lock = RecordingLock()
    lim._lock = lock
    lim.try_acquire(_A)
    lim.release(_A)
    assert lock.entered == 2


@pytest.mark.parametrize(("slots", "share"), [(1, 1), (2, 1), (4, 2), (5, 2), (32, 16)])
def test_one_account_holds_at_most_half_of_the_slots_and_at_least_one(
    slots: int, share: int
) -> None:
    limiter = fair_slots(slots)
    greedy = PrincipalRef(_A, "ada", PrincipalType.USER)
    for _ in range(share):
        _take(limiter, greedy)
    with pytest.raises(AppendConcurrencyLimitError) as refused:
        _take(limiter, greedy)
    if slots == 1:
        assert str(refused.value) == "All slots are taken."
    else:
        assert f"already uses {share} of this server's {slots} upload slots" in str(refused.value)
        _take(limiter, PrincipalRef(_B, "ada", PrincipalType.USER))()


def test_a_slot_given_back_is_free_for_the_same_account_again() -> None:
    limiter = fair_slots(2)
    release = _take(limiter, PrincipalRef(_A, "ada", PrincipalType.USER))
    release()
    _take(limiter, PrincipalRef(_A, "ada", PrincipalType.USER))


def test_the_running_tasks_of_an_account_have_a_share_of_their_own() -> None:
    limiter = fair_slots(4)
    ada = PrincipalRef(_A, "ada", PrincipalType.USER)
    for _ in range(2):
        _take(limiter, ada)
    first, second = _take(limiter, _task(_A)), _take(limiter, _task(_A))
    with pytest.raises(AppendConcurrencyLimitError, match="running tasks of your account"):
        _take(limiter, _task(_A))
    first()
    second()
    with pytest.raises(AppendConcurrencyLimitError, match="Your account already uses"):
        _take(limiter, ada)


def test_a_task_token_somebody_asked_for_counts_as_its_account() -> None:
    limiter = fair_slots(2)
    _take(limiter, PrincipalRef(_A, "ada", PrincipalType.USER))
    asked_for = PrincipalRef(
        _A, "ada", PrincipalType.USER, task_scope=TaskScope("dev", ["bronze.*"], uuid.uuid4())
    )
    with pytest.raises(AppendConcurrencyLimitError, match="Your account already uses"):
        _take(limiter, asked_for)
