"""Tests for the bound on processor time."""

from __future__ import annotations

import gc
import time

import pytest

from scripts.test_support.cpu_time import cpu_time_under


def test_time_spent_waiting_does_not_count() -> None:
    """A stalled runner is like a sleep: the process does not run."""
    with cpu_time_under(0.04):
        time.sleep(0.05)


def test_work_over_the_bound_fails_and_the_collector_is_back_on() -> None:
    """The bound still catches code that computes for too long."""
    with pytest.raises(AssertionError, match="processor time"), cpu_time_under(0.01):
        until = time.process_time() + 0.02
        while time.process_time() < until:
            pass
    assert gc.isenabled()
