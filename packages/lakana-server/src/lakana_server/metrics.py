"""The route `/metrics`: what a monitoring system reads, with a token of its own.

- **Off unless `LAKANA_METRICS__TOKEN` is set.** `create_app` adds `router` only then.
- **The token opens nothing else, and nothing else opens the route**
  (`lakana_server.deps.require_metrics_token`).
- **Numbers under closed lists** (`lakana_server.openmetrics`, `lakana_core.runs.metrics`).
- **It cannot be used to load the database.** One read serves every request of `CACHE_SECONDS`,
  requests during a read wait for it, a read that takes longer than `READ_SECONDS` fails, and one
  that hangs is not started a second time (`lakana_server.timed_work`). A failure is kept as long
  as a success.
- **Never old numbers.** When the database does not answer, neither does the route: 503, which a
  monitoring system reports as a target that is down.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, Depends, Request, Response

from lakana_core.runs.metrics import Facts
from lakana_server.deps import require_metrics_token
from lakana_server.errors import MetricsUnavailableError
from lakana_server.openmetrics import (
    OPENMETRICS,
    PROMETHEUS_TEXT,
    Scrape,
    render,
    wants_openmetrics,
)
from lakana_server.settings import METRICS_PATH
from lakana_server.timed_work import TimedWork, failure_reason

logger = logging.getLogger(__name__)

CACHE_SECONDS = 10.0
"""How long one read is reused: less than the 15 s between two scrapes that are usual."""

READ_SECONDS = 5.0
"""How long the read may take. With the readiness check before it, it stays below the 10 s a
monitoring system usually waits."""


class MetricsReport:
    """Reads what the metrics are made from, and reuses it for a while.

    Parameters
    ----------
    read
        Reads the database (`lakana_core.runs.metrics.read_facts`, its arguments bound).
    readiness
        Names the readiness checks that fail now (`ReadinessCheck.failed`).
    clock
        Monotonic seconds; `time.monotonic` by default.
    """

    def __init__(
        self,
        *,
        read: Callable[[], Facts],
        readiness: Callable[[], Awaitable[tuple[str, ...]]],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._read = read
        self._readiness = readiness
        self._clock = clock
        self._lock = asyncio.Lock()
        self._work = TimedWork("metrics", READ_SECONDS)
        self._cached: tuple[float, Scrape | None] | None = None

    async def scrape(self) -> Scrape:
        """Answer from the last read when it is recent enough, else read again.

        Returns
        -------
        Scrape
            What the metrics are made from.

        Raises
        ------
        MetricsUnavailableError
            If the database did not answer, now or at the last read that is still recent.
        """
        async with self._lock:
            if self._cached is None or self._clock() - self._cached[0] >= CACHE_SECONDS:
                failed_before = self._cached is not None and self._cached[1] is None
                scrape = await self._scrape(report=not failed_before)
                self._cached = (self._clock(), scrape)
            scrape = self._cached[1]
        if scrape is None:
            raise MetricsUnavailableError(
                "The catalog database did not answer, so there are no metrics now. The server's "
                "log says why, and /readyz whether the instance works."
            )
        return scrape

    async def _scrape(self, *, report: bool) -> Scrape | None:
        """Read once.

        Parameters
        ----------
        report
            Whether to log a failure: not when the read before failed too.

        Returns
        -------
        Scrape or None
            `None` when the database did not answer.
        """
        failed = await self._readiness()
        if "database" in failed:
            return None  # the readiness check has logged why
        try:
            facts = await self._work.within_time("database", self._read)
        except Exception as exc:
            if report:
                logger.warning(
                    "The metrics could not be read, so /metrics answers 503: %s.",
                    failure_reason(exc, READ_SECONDS),
                )
            return None
        return Scrape(facts=facts, storage_reachable="storage" not in failed)


router = APIRouter()


@router.get(METRICS_PATH, include_in_schema=False, dependencies=[Depends(require_metrics_token)])
async def metrics(request: Request) -> Response:
    """Answer the instance's metrics to a monitoring system.

    Parameters
    ----------
    request
        The current request, for its `Accept` header and `app.state.metrics`.

    Returns
    -------
    Response
        OpenMetrics text, or the older Prometheus text for a client that asks for that one.
    """
    scrape = await request.app.state.metrics.scrape()
    openmetrics = wants_openmetrics(", ".join(request.headers.getlist("accept")))
    return Response(
        render(scrape, openmetrics=openmetrics),
        headers={
            "Content-Type": OPENMETRICS if openmetrics else PROMETHEUS_TEXT,
            "Cache-Control": "no-store",
            "Vary": "Accept",
        },
    )
