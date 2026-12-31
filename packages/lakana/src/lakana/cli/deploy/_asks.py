"""What the releases ask of a person who upgrades a bundle, from 0.26.0 on.

A step the command can look up is looked up, and stops only the bundle it concerns: a setting in
`settings_in_the_way`, projects with Python assets by `PYTHON_PROJECTS`, and whether somebody has
decided how long query results are kept by `results_undecided`. The rest is in
`RELEASE_STEPS`. `scripts/tests/test_upgrade_steps.py` holds the upgrade notes against both.
"""

from __future__ import annotations

import re

from lakana.cli.deploy._bundle_files import release_key
from lakana.cli.deploy._docker import Config

RELEASE_STEPS: dict[str, str] = {
    "0.26.1": "Programs of your own that read Lakana's Parquet files must read version 2 data "
    "pages, and pyarrow 27 is needed where the Python SDK runs. 'lakana load' and new external "
    "tables refuse newline-delimited JSON with a line longer than 1,000,000 bytes, with NaN or "
    "Infinity, or with a whole number that needs more than 64 bits: change what writes such files.",
}
"""What a person must do before the upgrade to a release, for every release that asks something."""

PYTHON_PROJECTS = (
    "SELECT DISTINCT r.name FROM environment_deployments d "
    "JOIN environments e ON e.id = d.environment_id AND e.deleted_at IS NULL "
    "JOIN repositories r ON r.id = d.repository_id "
    "JOIN project_files f ON f.job_version_id = d.current_job_version_id "
    "WHERE lower(f.path) LIKE '%.py' ORDER BY r.name"
)
"""Asks the database for the deployed projects with a Python asset."""

LAST_TO_KEEP_ALL_RESULTS = "0.28.0"
"""The last release that kept every query result for ever."""

RESULTS_GO = (
    "The new release deletes the stored results of queries that ended more than 30 days ago, also "
    "those from before the upgrade, as soon as its workers start. A deleted result cannot be "
    "brought back. Tables, pipeline runs and task logs stay. To keep the results, answer no and "
    "set LAKANA_QUERY_RESULTS__KEEP_DAYS to forever, or to a number of days, for every worker, on "
    "every machine (in the bundle: under x-lakana-env in compose.yaml). Set it to 30 to agree "
    "without being asked."
)
"""What a person reads before the first upgrade to a release that deletes old results."""

_KEEP_DAYS = "LAKANA_QUERY_RESULTS__KEEP_DAYS"

_LEAST_WORKER_BYTES = 512 * 1024**2
_MEMORY = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([bkmgt]?)(?:i?b)?", re.ASCII)
_DISK = re.compile(
    r"\s*(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e\+?[0-9]{1,2})?\s*"
    r"(?:b|bytes?|[kmgt](?:i?b)?|(?:kilo|mega|giga|tera)bytes?)\s*",
    re.ASCII | re.I,
)
"""The size a worker accepts for `LAKANA_QUERY_LIMITS__MAX_TEMP_DIRECTORY_SIZE`."""


def steps_between(old: str, new: str) -> list[str]:
    """List what the releases on the way ask.

    Parameters
    ----------
    old
        The release the bundle has.
    new
        The release it is to have.

    Returns
    -------
    list of str
        One line for each release that asks something, the oldest first.
    """
    have, want = release_key(old), release_key(new)
    return [
        f"{version}: {text}"
        for version, text in RELEASE_STEPS.items()
        if (key := release_key(version)) and have and want and have < key <= want
    ]


def projects_need_a_new_lock(old: str, new: str) -> bool:
    """Say whether projects with Python assets must be locked and deployed again.

    Parameters
    ----------
    old
        The release the bundle has.
    new
        The release it is to have.

    Returns
    -------
    bool
        True for another minor version; from 1.0.0 on, only for another major one.
    """
    have, want = release_key(old), release_key(new)
    if have is None or want is None:
        return False
    parts = 1 if have[0] else 2
    return have[:parts] != want[:parts]


def _too_small(text: str) -> bool:
    """Say whether a memory limit is less than a worker needs.

    Parameters
    ----------
    text
        A number of bytes, or a number and a unit; units are binary.

    Returns
    -------
    bool
        False also for no limit, and for what cannot be read: the worker names that itself.
    """
    size = _MEMORY.fullmatch(text.strip().lower())
    if size is None:
        return False
    return (
        0 < float(size[1]) * 1024 ** " kmgt".index(size[2].strip("b") or " ") < _LEAST_WORKER_BYTES
    )


def results_undecided(old: str, config: Config, workers: list[str]) -> bool:
    """Say whether old query results would be deleted without anybody having decided it.

    Parameters
    ----------
    old
        The release the bundle has.
    config
        The bundle with its new files.
    workers
        The services that are workers.

    Returns
    -------
    bool
        True when `old` kept every result and a worker that runs has no kept period of its own.
    """
    have, last = release_key(old), release_key(LAST_TO_KEEP_ALL_RESULTS)
    if have is None or last is None or have > last:
        return False
    return any(
        config.limits(name)[1] != 0 and _KEEP_DAYS not in config.environment(name)
        for name in workers
    )


def _is_a_kept_period(text: str) -> bool:
    """Say whether a worker accepts a value of `LAKANA_QUERY_RESULTS__KEEP_DAYS`.

    Parameters
    ----------
    text
        The value.

    Returns
    -------
    bool
        Whether it is a whole number from 1 to 36500, or `forever`.
    """
    text = text.strip().lower()
    return text == "forever" or (
        re.fullmatch(r"[0-9]{1,5}", text) is not None and 1 <= int(text) <= 36_500
    )


def settings_in_the_way(config: Config, workers: list[str]) -> list[str]:
    """Find settings with which a service of the new release would not start.

    Parameters
    ----------
    config
        The bundle with its new files.
    workers
        The services that are workers.

    Returns
    -------
    list of str
        A sentence for each, which names the setting and not its value.
    """
    found = []
    for name in workers:
        limit, replicas = config.limits(name)
        if replicas == 0:
            continue
        settings = config.environment(name)
        if _too_small(limit):
            found.append(
                f"the containers of '{name}' may use less than 512 MB of memory, which a worker "
                "needs: raise LAKANA_WORKER_MEMORY in .env, to 1g or more"
            )
        if _too_small(settings.get("LAKANA_WORKER__MEMORY_LIMIT", "")):
            found.append(f"LAKANA_WORKER__MEMORY_LIMIT of '{name}' must be at least 512MB")
        disk = settings.get("LAKANA_QUERY_LIMITS__MAX_TEMP_DIRECTORY_SIZE")
        if disk is not None and not _DISK.fullmatch(disk):
            found.append(
                f"LAKANA_QUERY_LIMITS__MAX_TEMP_DIRECTORY_SIZE of '{name}' must be a number and a "
                "unit, such as 10GB"
            )
        if _KEEP_DAYS in settings and not _is_a_kept_period(settings[_KEEP_DAYS]):
            found.append(
                f"{_KEEP_DAYS} of '{name}' must be a number of days from 1 to 36500, or forever"
            )
    refused = config.environment("launcher").get("LAKANA_LAUNCHER__EGRESS_REFUSED", "")
    if refused and not refused.strip(", \t"):
        found.append(
            "LAKANA_LAUNCHER__EGRESS_REFUSED has only blanks or commas: list addresses, or leave "
            "it empty"
        )
    return found
