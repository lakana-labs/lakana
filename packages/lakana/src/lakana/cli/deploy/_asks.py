"""What the releases ask of a person who upgrades a bundle, from 0.26.0 on.

A step the command can look up is looked up, and stops only the bundle it concerns: a setting in
`settings_in_the_way`, projects with Python assets by `PYTHON_PROJECTS`. The rest is in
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
    refused = config.environment("launcher").get("LAKANA_LAUNCHER__EGRESS_REFUSED", "")
    if refused and not refused.strip(", \t"):
        found.append(
            "LAKANA_LAUNCHER__EGRESS_REFUSED has only blanks or commas: list addresses, or leave "
            "it empty"
        )
    return found
