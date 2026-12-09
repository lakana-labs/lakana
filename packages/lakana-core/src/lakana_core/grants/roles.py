"""The five role templates and their action bundles."""

from __future__ import annotations

import enum

from lakana_core.auth import Action


# Custom roles (#443) are not supported yet. A bare role name is Lakana's: these five and any
# built-in role a later release adds. A custom role will always hold CUSTOM_ROLE_MARK, so the two
# can never collide, and a built-in role's actions only ever grow (#974).
class Role(enum.StrEnum):
    """A built-in role: a named set of actions, so that most grants need not list actions.

    A later release may add a built-in role, and a role's actions may grow but never shrink. A
    role name with a colon, such as team:auditor, is kept for custom roles, which Lakana does not
    have yet.
    """

    VIEWER = "VIEWER"
    ANALYST = "ANALYST"
    DATA_SCIENTIST = "DATA_SCIENTIST"
    DATA_ENGINEER = "DATA_ENGINEER"
    ADMIN = "ADMIN"


CUSTOM_ROLE_MARK = ":"
"""What every custom role's name will hold, so that no custom role can take a built-in's name."""


_VIEWER_ACTIONS = frozenset({Action.READ_ENVIRONMENT, Action.READ_NAMESPACE, Action.READ_TABLE})
_ANALYST_ACTIONS = _VIEWER_ACTIONS | {Action.SUBMIT_QUERY}
_DATA_SCIENTIST_ACTIONS = _ANALYST_ACTIONS | {Action.CREATE_TABLE, Action.WRITE_TABLE}
_DATA_ENGINEER_ACTIONS = _DATA_SCIENTIST_ACTIONS | {
    Action.CREATE_NAMESPACE,
    Action.MANAGE_NAMESPACE,
    Action.DROP_NAMESPACE,
    Action.DROP_TABLE,
    Action.MANAGE_CONNECTION,
}

ROLE_ACTIONS: dict[Role, frozenset[Action]] = {
    Role.VIEWER: _VIEWER_ACTIONS,
    Role.ANALYST: _ANALYST_ACTIONS,
    Role.DATA_SCIENTIST: _DATA_SCIENTIST_ACTIONS,
    Role.DATA_ENGINEER: _DATA_ENGINEER_ACTIONS,
    Role.ADMIN: frozenset(Action) - {Action.READ_QUERY_TEXT},
}
"""What each role can do.

`admin` holds every action but `READ_QUERY_TEXT`: seeing other people's SQL text in the audit
log is granted to a person on its own (#88), so that administering the instance does not by
itself show what everyone queried.

`data_scientist` sits between `analyst` and `data_engineer`: it can persist
engineered features, model outputs, and predictions into existing
tables/namespaces (`CREATE_TABLE`, `WRITE_TABLE`), but cannot create, alter,
or drop namespaces, nor drop tables — those stay a `data_engineer`/
governance action. ML engineers are covered by the same role; if their
needs diverge from data scientists' in practice, that is a one-line
addition here, not a redesign.

`data_engineer` also manages the connections of an environment (`MANAGE_CONNECTION`): it may
give a connection a new secret or keep the one bound to it, but naming any other secret, or
moving the address of a connection that has one, also needs `MANAGE_SECRET`, which only `admin`
carries.
"""
