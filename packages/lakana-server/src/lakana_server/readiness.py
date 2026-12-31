"""The readiness check behind `GET /readyz`: the database, the storage and a worker.

The route needs no sign-in, so it is built so that it cannot be used against the instance:

- **It reveals names only.** The answer lists which of `database`, `storage` and `worker`
  failed; never a host, an environment, an error text or a version. The reasons go to the log.
- **It cannot amplify load.** One answer is reused for `LAKANA_READINESS__CACHE_SECONDS`, and
  requests that arrive while a check runs wait for that one check. However often the route is
  asked, a server process reads the database once and asks each storage once per period.
- **It is bounded in time and in threads.** The database read and the storage probes each get
  `LAKANA_READINESS__TIMEOUT_SECONDS`. A check runs in a daemon thread of its own; one that
  is still running from an earlier request (a hanging connection) counts as failed and is not
  started a second time, so a hanging database or storage holds at most one thread each.

There is no rate limit on top: past the cache a request costs what `/healthz` costs, and a
limit would make a monitoring system's own probes fail.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from lakana_core.identifiers import shown
from lakana_core.log_events import LogEvent, log_event
from lakana_core.readiness import READINESS_CHECKS, DatabaseFindings
from lakana_core.storage.resolver import ResolvedStorage
from lakana_server.timed_work import TimedWork, failure_reason

logger = logging.getLogger(__name__)

_NOT_CHECKED = "not checked, because the database did not answer"
"""The reason given for the storage and the worker when the database failed."""


class ReadinessCheck:
    """Run the readiness checks with a time limit each, and reuse the answer for a while.

    Parameters
    ----------
    read
        Reads the database (`lakana_core.readiness.read_database`, its arguments bound).
    probe
        Probes one storage (`lakana_core.readiness.probe_storage`).
    timeout_seconds
        The time limit of the database read, and of the storage probes together.
    cache_seconds
        How long one answer is reused.
    clock
        Monotonic seconds; `time.monotonic` by default.
    """

    def __init__(
        self,
        *,
        read: Callable[[], DatabaseFindings],
        probe: Callable[[ResolvedStorage], None],
        timeout_seconds: float,
        cache_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._read = read
        self._probe = probe
        self._timeout = timeout_seconds
        self._cache_seconds = cache_seconds
        self._clock = clock
        self._lock = asyncio.Lock()
        self._cached: tuple[float, tuple[str, ...]] | None = None
        self._work = TimedWork("readiness", timeout_seconds)
        self._reported: tuple[str, ...] = ()

    async def failed(self) -> tuple[str, ...]:
        """Say which checks fail now, from the cache when the last answer is recent enough.

        Returns
        -------
        tuple of str
            The failed checks, in the order of `READINESS_CHECKS`; empty when ready.
        """
        async with self._lock:
            cached = self._cached
            if cached is not None and self._clock() - cached[0] < self._cache_seconds:
                return cached[1]
            reasons = await self._evaluate()
            failed = tuple(name for name in READINESS_CHECKS if name in reasons)
            self._cached = (self._clock(), failed)
            self._report(failed, reasons)
            return failed

    async def _evaluate(self) -> dict[str, str]:
        """Run the checks once.

        Returns
        -------
        dict of str to str
            The reason of each failed check, by its name; for the log only.
        """
        try:
            findings = await self._work.within_time("database", self._read)
        except Exception as exc:
            return {
                "database": failure_reason(exc, self._timeout),
                "storage": _NOT_CHECKED,
                "worker": _NOT_CHECKED,
            }
        reasons: dict[str, str] = {}
        if not findings.worker_alive:
            reasons["worker"] = "no worker has written a heartbeat within the lease"
        broken = await self._probe_all(findings)
        if broken:
            reasons["storage"] = "; ".join(broken)
        return reasons

    async def _probe_all(self, findings: DatabaseFindings) -> list[str]:
        """Probe every storage at once, within one time limit.

        Parameters
        ----------
        findings
            What the database read found.

        Returns
        -------
        list of str
            One reason per environment whose storage failed.
        """
        broken: list[str] = []
        probes: dict[str, asyncio.Future[None]] = {}
        for target in findings.storages:
            storage = target.storage
            if storage is None:
                broken.append(
                    f"environment {shown(target.environment)}: it does not exist, or its storage "
                    "secret or the master key is missing"
                )
                continue
            started = self._work.start(
                f"storage:{target.environment}", lambda s=storage: self._probe(s)
            )
            if started is None:
                broken.append(
                    f"environment {shown(target.environment)}: the probe started earlier has "
                    "not ended"
                )
            else:
                probes[target.environment] = started
        if probes:
            await asyncio.wait(probes.values(), timeout=self._timeout)
        for environment, future in probes.items():
            if not future.done():
                future.cancel()
                broken.append(
                    f"environment {shown(environment)}: no answer within {self._timeout:g} s"
                )
            elif (error := future.exception()) is not None:
                broken.append(f"environment {shown(environment)}: {type(error).__name__}")
        return broken

    def _report(self, failed: tuple[str, ...], reasons: dict[str, str]) -> None:
        """Log a change of the answer: once when it starts failing, once when it is back.

        Parameters
        ----------
        failed
            The failed checks.
        reasons
            Their reasons.
        """
        if failed == self._reported:
            return
        self._reported = failed
        if failed:
            logger.warning(
                "The instance is not ready: /readyz answers 503. %s.",
                "; ".join(f"{name}: {reasons[name]}" for name in failed),
                extra=log_event(LogEvent.READINESS_FAILED),
            )
        else:  # it failed before, or the answer would not have changed
            logger.info(
                "The instance is ready again: /readyz answers 200.",
                extra=log_event(LogEvent.READINESS_RECOVERED),
            )
