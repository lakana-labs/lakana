"""`lakana row-filter *` and `lakana column-mask *`."""

from __future__ import annotations

from typing import Annotated, Any, Protocol

import typer

from lakana.cli import _output
from lakana.cli._override import OVERRIDE_MANAGED, OVERRIDE_REASON, override_reason
from lakana.cli._state import (
    CliState,
    confirm,
    resolve_environment,
    split_table_name,
    state_of,
)
from lakana.cli.grants import exactly_one, subject_of

row_filter_app = typer.Typer(help="Manage row filters.", no_args_is_help=True)
column_mask_app = typer.Typer(help="Manage column masks.", no_args_is_help=True)

_PRINCIPAL = Annotated[str | None, typer.Option("--principal", help="Principal name.")]
_GROUP = Annotated[str | None, typer.Option("--group", help="Group name.")]
_ENV = Annotated[str | None, typer.Option("--env", help="Environment (default: the profile's).")]
_FILTER_ENV = Annotated[str | None, typer.Option("--env", help="Only this environment.")]
_EXPRESSION = Annotated[str, typer.Option("--expression", help="Restricted SQL expression.")]
_YES = Annotated[bool, typer.Option("--yes", help="Don't ask for confirmation.")]
_COLUMNS = ["id", "subject", "environment", "namespace", "table", "expression", "bound"]
_DROPPABLE = ["environment", "id", "namespace", "bound"]
"""What a policy listing leaves out first on a narrow terminal; subject and table stay.

`bound` goes last: it only matters for a policy of an earlier release that was not bound.
"""


class _HasBound(Protocol):
    """What says whether a policy follows its columns."""

    @property
    def bound(self) -> bool | None:
        """Whether the policy is bound; `None` from a server before this release."""


def _yes_no(item: _HasBound) -> str:
    """Say whether a policy follows its columns.

    Parameters
    ----------
    item
        A row filter or column mask.

    Returns
    -------
    str
        `yes` or `no`; a server before this release does not say, shown as `?`.
    """
    return "?" if item.bound is None else "yes" if item.bound else "no"


def _target(
    state: CliState,
    table: str,
    principal: str | None,
    group: str | None,
    env: str | None,
    why: str | None,
) -> dict[str, Any]:
    """Resolve what a new row filter or column mask applies to.

    Parameters
    ----------
    state
        The CLI state.
    table
        The qualified table name.
    principal
        `--principal`.
    group
        `--group`.
    env
        `--env`, or `None` for the profile's environment.
    why
        The override reason, or `None`.

    Returns
    -------
    dict
        The keyword arguments the SDK's `create` takes for them.

    Raises
    ------
    CliError
        Unless exactly one of `principal` and `group` is given.
    """
    exactly_one(principal, group, "--principal or --group")
    namespace, name = split_table_name(table)
    return {
        "principal": principal,
        "group": group,
        "environment": resolve_environment(state, env),
        "namespace": namespace,
        "table": name,
        "override_reason": why,
    }


@row_filter_app.command("create")
def create_row_filter(
    ctx: typer.Context,
    table: str,
    expression: _EXPRESSION,
    principal: _PRINCIPAL = None,
    group: _GROUP = None,
    env: _ENV = None,
    override_managed: OVERRIDE_MANAGED = False,
    reason: OVERRIDE_REASON = None,
) -> None:
    """Restrict which rows of TABLE (namespace.table) a principal or group sees.

    Parameters
    ----------
    ctx
        The Typer context.
    table
        The qualified table name.
    expression
        The filter expression.
    principal
        The principal it applies to.
    group
        The group it applies to.
    env
        The environment.
    override_managed
        `--override-managed`: create the row filter although an access file manages its scope.
    reason
        `--reason`: why you create the row filter anyway.
    """
    state = state_of(ctx)
    target = _target(state, table, principal, group, env, override_reason(override_managed, reason))
    row_filter = state.client().row_filters.create(**target, expression=expression)
    _output.done(
        state,
        f"Created row filter {_output.inline(row_filter.id)} on "
        f"{_output.inline(target['environment'])}/{_output.inline(table)}",
        row_filter,
    )


@row_filter_app.command("list")
def list_row_filters(
    ctx: typer.Context, principal: _PRINCIPAL = None, group: _GROUP = None, env: _FILTER_ENV = None
) -> None:
    """List active row filters, optionally filtered.

    The table names who each row filter is for in `subject`. When the terminal is too narrow it
    leaves out `environment`, `id`, `namespace` and `bound`, in that order; `--output json`
    always has every field.

    Parameters
    ----------
    ctx
        The Typer context.
    principal
        Only filters for this principal.
    group
        Only filters for this group.
    env
        Only filters in this environment.
    """
    state = state_of(ctx)
    filters = list(
        state.client().row_filters.iter(principal_name=principal, group_name=group, environment=env)
    )
    _output.emit_list(
        state,
        filters,
        columns=_COLUMNS,
        droppable=_DROPPABLE,
        derived={"subject": subject_of, "bound": _yes_no},
        whole=["subject", "bound"],
    )


@row_filter_app.command("revoke")
def revoke_row_filter(
    ctx: typer.Context,
    row_filter_id: str,
    yes: _YES = False,
    override_managed: OVERRIDE_MANAGED = False,
    reason: OVERRIDE_REASON = None,
) -> None:
    """Revoke row filter ROW_FILTER_ID.

    Take the id from `row-filter list`; on a narrow terminal the table leaves it out, so widen the
    terminal or use `--output json`.

    Parameters
    ----------
    ctx
        The Typer context.
    row_filter_id
        The filter id.
    yes
        Skip the confirmation prompt.
    override_managed
        `--override-managed`: revoke the row filter although an access file manages its scope.
    reason
        `--reason`: why you revoke the row filter anyway.
    """
    why = override_reason(override_managed, reason)
    state = state_of(ctx)
    confirm(state, f"Revoke row filter {row_filter_id}?", yes)
    state.client().row_filters.revoke(row_filter_id, override_reason=why)
    _output.done(state, f"Revoked row filter {row_filter_id}")


@column_mask_app.command("create")
def create_column_mask(
    ctx: typer.Context,
    table: str,
    column: str,
    expression: _EXPRESSION,
    principal: _PRINCIPAL = None,
    group: _GROUP = None,
    env: _ENV = None,
    override_managed: OVERRIDE_MANAGED = False,
    reason: OVERRIDE_REASON = None,
) -> None:
    """Mask COLUMN of TABLE (namespace.table) for a principal or group.

    Parameters
    ----------
    ctx
        The Typer context.
    table
        The qualified table name.
    column
        The column to mask.
    expression
        The replacement expression.
    principal
        The principal it applies to.
    group
        The group it applies to.
    env
        The environment.
    override_managed
        `--override-managed`: create the column mask although an access file manages its scope.
    reason
        `--reason`: why you create the column mask anyway.
    """
    state = state_of(ctx)
    target = _target(state, table, principal, group, env, override_reason(override_managed, reason))
    mask = state.client().column_masks.create(**target, column=column, expression=expression)
    _output.done(
        state,
        f"Created column mask {_output.inline(mask.id)} on "
        f"{_output.inline(target['environment'])}/{_output.inline(table)}.{_output.inline(column)}",
        mask,
    )


@column_mask_app.command("list")
def list_column_masks(
    ctx: typer.Context, principal: _PRINCIPAL = None, group: _GROUP = None, env: _FILTER_ENV = None
) -> None:
    """List active column masks, optionally filtered.

    The table names who each column mask is for in `subject`. When the terminal is too narrow it
    leaves out `environment`, `id`, `namespace` and `bound`, in that order; `--output json`
    always has every field.

    Parameters
    ----------
    ctx
        The Typer context.
    principal
        Only masks for this principal.
    group
        Only masks for this group.
    env
        Only masks in this environment.
    """
    state = state_of(ctx)
    masks = list(
        state.client().column_masks.iter(
            principal_name=principal, group_name=group, environment=env
        )
    )
    _output.emit_list(
        state,
        masks,
        columns=[*_COLUMNS[:5], "column", "expression", "bound"],
        droppable=[*_DROPPABLE, "expression"],
        derived={"subject": subject_of, "bound": _yes_no},
        whole=["subject", "bound"],
    )


@column_mask_app.command("revoke")
def revoke_column_mask(
    ctx: typer.Context,
    column_mask_id: str,
    yes: _YES = False,
    override_managed: OVERRIDE_MANAGED = False,
    reason: OVERRIDE_REASON = None,
) -> None:
    """Revoke column mask COLUMN_MASK_ID.

    Take the id from `column-mask list`; on a narrow terminal the table leaves it out, so widen the
    terminal or use `--output json`.

    Parameters
    ----------
    ctx
        The Typer context.
    column_mask_id
        The mask id.
    yes
        Skip the confirmation prompt.
    override_managed
        `--override-managed`: revoke the column mask although an access file manages its scope.
    reason
        `--reason`: why you revoke the column mask anyway.
    """
    why = override_reason(override_managed, reason)
    state = state_of(ctx)
    confirm(state, f"Revoke column mask {column_mask_id}?", yes)
    state.client().column_masks.revoke(column_mask_id, override_reason=why)
    _output.done(state, f"Revoked column mask {column_mask_id}")


def register(app: typer.Typer) -> None:
    """Add the `row-filter` and `column-mask` groups to the root app.

    Parameters
    ----------
    app
        The root app.
    """
    app.add_typer(row_filter_app, name="row-filter")
    app.add_typer(column_mask_app, name="column-mask")
