"""The check for a newer release of Lakana, off unless `LAKANA_UPDATE_CHECK__ENABLED` is true.

- **Off means nothing is sent.** `create_app` starts the check only when the setting is on and the
  server runs a release; otherwise no task, no thread and no HTTP client exists.
- **What leaves the machine:** one ``GET`` of `INDEX_URL` a day, with the user agent `USER_AGENT`.
  No version, no id and no number of this instance.
- **PyPI is the source** because a release is on GitHub before it can be installed, and sometimes
  one that never will be. ``lakana`` is the last package of a release to be published.
- **The answer is untrusted.** `newest_release` keeps the highest version that has the exact form
  ``N.N.N`` and a wheel that is not yanked. Nothing else of the answer is stored or shown, and
  the log has at most the number of its HTTP status. Links are built from that version by whoever
  shows it.
- **It never matters to the instance's health.** A failed check names no version, so that a
  withdrawn release is not named for days, and changes neither the state of
  `GET /api/v1/status` nor `/readyz`.

The result lives in this process: with several servers each asks for itself.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from random import SystemRandom
from typing import Literal

from lakana_core.net.https_json import FetchFailed, fetch_listing
from lakana_server.settings import UpdateCheckConfig
from lakana_server.timed_work import StillRunning, TimedWork

logger = logging.getLogger(__name__)

INDEX_HOST = "pypi.org"
INDEX_URL = f"https://{INDEX_HOST}/simple/lakana/"
"""PyPI's list of the files of every release of the package ``lakana``."""

INDEX_TYPE = "application/vnd.pypi.simple.v1+json"
"""The JSON form of that list (PEP 691)."""

MAX_BYTES = 1024 * 1024
"""The largest list read; it was 21 KB with 18 releases."""

USER_AGENT = "lakana"
"""What the request calls itself: no version, unlike the HTTP library's own default."""

FIRST_CHECK_SECONDS = (60.0, 600.0)
"""The first check comes at a random moment in this span after the start, so that a server that
restarts again and again does not ask each time."""

INTERVAL_SECONDS = 24 * 60 * 60.0

_WAIT_SECONDS = 30.0
"""How long one check is waited for; its lookup and its request have shorter limits of their own."""

NOT_A_LIST = "the answer is not a list of releases"
UNEXPECTED = "an unexpected error"
NO_ANSWER = "no answer in time"

_NUMBER = r"(0|[1-9][0-9]{0,5})"
_VERSION = rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}"
_RELEASE = re.compile(rf"\A{_VERSION}\Z")
_WHEEL = re.compile(rf"\Alakana-{_VERSION}-py3-none-any\.whl\Z")

Version = tuple[int, int, int]
CheckState = Literal["off", "waiting", "ok", "failed"]


def release_of(version: str) -> Version | None:
    """Read a version that is a release.

    Parameters
    ----------
    version
        A version as a package's metadata gives it.

    Returns
    -------
    tuple of int, or None
        Its three numbers; `None` for a pre-release, a development build and anything else.
    """
    match = _RELEASE.match(version)
    return None if match is None else (int(match[1]), int(match[2]), int(match[3]))


def newest_release(document: object) -> Version | None:
    """Find the newest release in PyPI's list of files.

    Parameters
    ----------
    document
        The parsed answer; anything may be in it.

    Returns
    -------
    tuple of int, or None
        The highest release with a wheel that is not yanked; `None` when there is none.

    Raises
    ------
    FetchFailed
        If the answer is no list of files, or names no release of Lakana at all, yanked or not:
        the form of its entries has changed then, and "nothing newer" would be wrong.
    """
    files = document.get("files") if isinstance(document, dict) else None
    if not isinstance(files, list):
        raise FetchFailed(NOT_A_LIST)
    found: list[Version] = []
    any_release = False
    for file in files:
        name = file.get("filename") if isinstance(file, dict) else None
        match = _WHEEL.match(name) if isinstance(name, str) else None
        if match is None:
            continue
        any_release = True
        if file.get("yanked", False) is False:
            found.append((int(match[1]), int(match[2]), int(match[3])))
    if not any_release:
        raise FetchFailed(NOT_A_LIST)
    return max(found, default=None)


@dataclass(frozen=True)
class UpdateNotice:
    """What the check knows.

    Parameters
    ----------
    check
        `off`, `waiting` (on, and not asked yet), `ok` or `failed` (the last try).
    newer_version
        The newest release, as ``N.N.N``, when it is newer than this server; else `None`.
    checked_at
        When PyPI last gave a list, also before a failed check; `None` before the first.
    """

    check: CheckState
    newer_version: str | None = None
    checked_at: datetime | None = None


OFF = UpdateNotice(check="off")


class UpdateCheck:
    """Asks PyPI once a day which release is the newest.

    Parameters
    ----------
    config
        The operator's settings.
    running
        This server's release.
    now
        The clock.
    sleep
        Waits for a number of seconds; a test may replace it.
    """

    def __init__(
        self,
        config: UpdateCheckConfig,
        running: Version,
        *,
        now: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self._config = config
        self._running = running
        self._now = now
        self._sleep = sleep
        self._work = TimedWork("update-check", _WAIT_SECONDS)
        self._reported = ""
        self.notice = UpdateNotice(check="waiting")

    async def run(self) -> None:
        """Check for as long as the server runs."""
        await self._sleep(SystemRandom().uniform(*FIRST_CHECK_SECONDS))
        while True:
            await self.check()
            await self._sleep(INTERVAL_SECONDS)

    async def check(self) -> None:
        """Ask once; a failure drops the version it knew and is logged when its reason is new."""
        newest: Version | None = None
        reason = ""
        try:
            newest = newest_release(await self._work.within_time("pypi", self._fetch))
        except FetchFailed as failed:
            reason = failed.reason
        except (TimeoutError, StillRunning):
            reason = NO_ANSWER
        except Exception:  # whatever it is, the server and the next check go on
            reason = UNEXPECTED
        if reason:
            self.notice = UpdateNotice("failed", None, self.notice.checked_at)
        elif newest is not None and newest > self._running:
            self.notice = UpdateNotice("ok", ".".join(map(str, newest)), self._now())
        else:
            self.notice = UpdateNotice("ok", None, self._now())
        self._report(reason)

    def _fetch(self) -> object:
        """Fetch the list.

        Returns
        -------
        object
            The parsed answer.
        """
        return fetch_listing(
            INDEX_URL,
            allowed_hosts=(INDEX_HOST,),
            accept=INDEX_TYPE,
            max_bytes=MAX_BYTES,
            user_agent=USER_AGENT,
            proxy=self._config.proxy,
            ca_bundle=self._config.ca_bundle,
        )

    def _report(self, reason: str) -> None:
        """Log a change: once when the check starts failing, or fails differently, or works again.

        Parameters
        ----------
        reason
            Why it failed, one of the fixed reasons; empty when it worked.
        """
        if reason == self._reported:
            return
        self._reported = reason
        if reason:
            logger.warning(
                "The check for a new version of Lakana failed: %s. It asks %s again in 24 hours; "
                "nothing else is affected. LAKANA_UPDATE_CHECK__ENABLED=false turns it off.",
                reason,
                INDEX_HOST,
            )
        else:
            logger.info("The check for a new version of Lakana works again.")


def update_check_of(
    config: UpdateCheckConfig, version: str, now: Callable[[], datetime]
) -> UpdateCheck | None:
    """Make the check, if there is one to make.

    Parameters
    ----------
    config
        The operator's settings.
    version
        This server's version.
    now
        The clock.

    Returns
    -------
    UpdateCheck or None
        The check; `None` when it is off, or when this server is no release and so has nothing to
        compare.
    """
    if not config.enabled:
        return None
    running = release_of(version)
    if running is None:
        logger.info(
            "LAKANA_UPDATE_CHECK__ENABLED is true, but this server is not a release, so it does "
            "not ask for a newer one."
        )
        return None
    logger.info(
        "This server asks %s once a day which release of Lakana is the newest "
        "(LAKANA_UPDATE_CHECK__ENABLED).",
        INDEX_HOST,
    )
    return UpdateCheck(config, running, now=now)
