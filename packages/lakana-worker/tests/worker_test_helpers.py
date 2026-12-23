"""Shared helpers for the lakana-worker test suite.

The module name is deliberately repo-unique, matching
`lakana-core/tests/core_test_helpers.py`'s own naming for the same reason: this
package's `tests/` directory has no `__init__.py`, so pytest's default
"prepend" import mode resolves a bare top-level module name first-wins
across the whole workspace's `sys.path` — a second `helpers.py` (or a second
`core_test_helpers.py`) here would collide with lakana-core's.
"""

import os
import uuid
from collections.abc import Mapping

from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, Securable
from lakana_core.errors import PermissionDenied


class ActionAllowList:
    """Permits exactly the listed actions, on any securable, and records every check.

    Parameters
    ----------
    *allowed
        The actions to permit.
    """

    def __init__(self, *allowed: Action) -> None:
        self.allowed = frozenset(allowed)
        self.seen: list[tuple[Action, Securable]] = []

    def authorize(self, principal: PrincipalRef, action: Action, securable: Securable) -> None:
        """Record the check and refuse any action not in the allow list.

        Parameters
        ----------
        principal
            The actor requesting the action.
        action
            The action requested.
        securable
            The object acted upon.

        Raises
        ------
        PermissionDenied
            If `action` is not allowed.
        """
        self.seen.append((action, securable))
        if action not in self.allowed:
            raise PermissionDenied(f"may not {action.value}")

    def permits(self, principal: PrincipalRef, action: Action, securable: Securable) -> bool:
        """Answer as `authorize` would, without recording.

        Parameters
        ----------
        principal
            The actor the question is about.
        action
            The action in question.
        securable
            The object in question.

        Returns
        -------
        bool
            Whether `action` is allowed.
        """
        return action in self.allowed


class ReadsById(AllowAllAuthorization):
    """Allow-all, except that `READ_TABLE` is decided by the principal's id.

    Parameters
    ----------
    readers
        The ids of the principals that may read a table.
    """

    def __init__(self, readers: set[uuid.UUID]) -> None:
        self.readers = readers

    def permits(self, principal: PrincipalRef, action: Action, securable: Securable) -> bool:
        """Refuse `READ_TABLE` to anyone not in `readers`.

        Parameters
        ----------
        principal
            The actor.
        action
            The action.
        securable
            The object.

        Returns
        -------
        bool
            Whether the actor may do it.
        """
        return action is not Action.READ_TABLE or principal.id in self.readers

    def authorize(self, principal: PrincipalRef, action: Action, securable: Securable) -> None:
        """Raise as `permits` answers, so that a query's own read check agrees with it.

        Parameters
        ----------
        principal
            The actor.
        action
            The action.
        securable
            The object.

        Raises
        ------
        PermissionDenied
            When `permits` is false.
        """
        if not self.permits(principal, action, securable):
            raise PermissionDenied("denied")


def local_prefixes(parameters: Mapping[str, object]) -> tuple[str, ...]:
    """Name the directory of every local file a rewritten query reads, as read prefixes.

    The query process opens only the locations it is given (allow-list mode). A test that hands
    `execute_query` local files of its own gives it their directories, as the pipeline gives it
    the locations of the tables a query reads.

    Parameters
    ----------
    parameters
        The rewritten query's variables; every list among them is a list of files.

    Returns
    -------
    tuple of str
        Each file's directory followed by ``/``, sorted, without duplicates.
    """
    return tuple(
        sorted(
            {
                os.path.dirname(url) + "/"
                for value in parameters.values()
                if isinstance(value, list)
                for url in value
            }
        )
    )
