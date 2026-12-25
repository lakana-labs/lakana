"""The CLI refuses a setting under an old name, before it starts a local server."""

# jscpd:ignore-start -- a copy: this package may not import the ones that hold the others.
from collections.abc import Iterable, Mapping
from types import MappingProxyType

# B105 below: these are names of settings, not credentials.
REMOVED_SETTINGS: Mapping[str, str] = MappingProxyType(
    {
        "LAKANA_AUTH_AUDIT__PER_IP_PER_MINUTE": "LAKANA_AUDIT__SIGN_IN_FAILURES_PER_IP_PER_MINUTE",
        "LAKANA_BIND": "LAKANA_PUBLISHED_ADDRESS",
        "LAKANA_BOOTSTRAP_ADMIN": "LAKANA_BOOTSTRAP__ADMIN",
        "LAKANA_BOOTSTRAP_PAT_KEY_ID": "LAKANA_BOOTSTRAP__PAT_KEY_ID",
        "LAKANA_BOOTSTRAP_PAT_SECRET": "LAKANA_BOOTSTRAP__PAT_SECRET",  # nosec B105
        "LAKANA_BOOTSTRAP_TOKEN_FILE": "LAKANA_BOOTSTRAP__TOKEN_FILE",  # nosec B105
        "LAKANA_DENIAL_AUDIT__PER_PRINCIPAL_PER_MINUTE": (
            "LAKANA_AUDIT__DENIALS_PER_PRINCIPAL_PER_MINUTE"
        ),
        "LAKANA_EGRESS_REFUSED": "LAKANA_LAUNCHER__EGRESS_REFUSED",
        "LAKANA_EGRESS_UPSTREAM_PROXY": "LAKANA_EGRESS__UPSTREAM_PROXY",
        "LAKANA_INGESTION_ROOTS": "LAKANA_LAUNCHER__INGESTION_ROOTS",
        "LAKANA_RUNNER": "LAKANA_RUN__RUNNER",
        "LAKANA_VIEW_AUDIT__ENABLED": "LAKANA_AUDIT__VIEWS_ENABLED",
        "LAKANA_VIEW_AUDIT__WINDOW_MINUTES": "LAKANA_AUDIT__VIEW_WINDOW_MINUTES",
    }
)
"""Each setting name Lakana read before 0.26.0, with the name it has now.

The same table is in `lakana_core.removed_settings`, `lakana_worker.launcher.removed_settings` and
`lakana.cli._removed_settings`, because none of the three may import another; a test holds them
equal.
"""

REMOVED_GROUPS: Mapping[str, str] = MappingProxyType(
    {
        "LAKANA_AUTH_AUDIT": "LAKANA_AUDIT__SIGN_IN_FAILURES_PER_IP_PER_MINUTE",
        "LAKANA_DENIAL_AUDIT": "LAKANA_AUDIT__DENIALS_PER_PRINCIPAL_PER_MINUTE",
        "LAKANA_VIEW_AUDIT": "LAKANA_AUDIT__VIEWS_ENABLED and LAKANA_AUDIT__VIEW_WINDOW_MINUTES",
    }
)
"""Each group of settings Lakana read before 0.26.0, also as one JSON value under the group's own
name, with the names its settings have now."""


BUNDLE_RENAMED_SETTINGS: Mapping[str, str] = MappingProxyType(
    {**REMOVED_SETTINGS, "LAKANA_PORT": "LAKANA_PUBLISHED_PORT"}
)
"""Each old name in the `.env` of a Compose bundle, with its new one.

`LAKANA_PORT` is still the port a server process listens on; only the bundle's `.env` used it for
the port of the host.
"""


def removed_settings_problem(environ: Iterable[str]) -> str | None:
    """Say which settings are set under a name that is no longer read, and their new names.

    An old name must stop a start: ignored, its setting would run with its default. That holds
    for an empty value and when the new name is set too.

    Parameters
    ----------
    environ
        The names of the variables that are set, or the environment itself. Names match in any
        letter case, as the settings are read. A value is never part of the answer.

    Returns
    -------
    str or None
        One message with every old name found and its new one; `None` when there is none.
    """
    found = []
    for name in sorted(environ):
        new = REMOVED_SETTINGS.get(name.upper())
        group = REMOVED_GROUPS.get(name.upper().split("__")[0])
        if new is not None:
            found.append(f"{name} is now {new}, with the same value")
        elif group is not None:
            found.append(f"{name} held a group of settings: set each value on its own, as {group}")
    if not found:
        return None
    return (
        f"{len(found)} setting{'s are' if len(found) > 1 else ' is'} set under a name that Lakana "
        "no longer reads. Use the new names instead: " + "; ".join(found) + ". Nothing was started."
    )


# jscpd:ignore-end
