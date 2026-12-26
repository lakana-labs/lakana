"""A bound on the processor time of a piece of code, for tests that guard against slow growth.

A bound in elapsed time fails when a CI runner stalls, whatever the code does: on 26 Dec 2026 a step
of 0.05 s took 4 s there. Processor time leaves out the time the process does not run. The garbage
collector is off meanwhile, because one full collection in a test process that ran thousands of
tests takes seconds and says nothing about the code.

For code that computes. A test of something that waits (a join, a deadline, a stop) needs elapsed
time: let the thing it must not wait for take 30 s, end it with an event, and allow 20.

Standard library only, so every package's tests can import it.
"""

from __future__ import annotations

import gc
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager


def cpu_time_of(call: Callable[[], object]) -> float:
    """Measure the processor time of a call, for a test that compares two of them.

    Parameters
    ----------
    call
        What to run.

    Returns
    -------
    float
        Seconds.
    """
    collecting = gc.isenabled()
    gc.disable()
    started = time.process_time()
    try:
        call()
        return time.process_time() - started
    finally:
        if collecting:
            gc.enable()


@contextmanager
def cpu_time_under(seconds: float) -> Generator[None]:
    """Fail unless the block takes less than `seconds` of this process's processor time.

    Parameters
    ----------
    seconds
        The bound; far above what the block takes, far below what the slow way took.

    Yields
    ------
    None
        Control to the block.

    Raises
    ------
    AssertionError
        If the block took `seconds` or more.
    """
    collecting = gc.isenabled()
    gc.disable()
    started = time.process_time()
    try:
        yield
        took = time.process_time() - started
    finally:
        if collecting:
            gc.enable()
    assert took < seconds, f"took {took:.2f} s of processor time, the bound is {seconds:g} s"
