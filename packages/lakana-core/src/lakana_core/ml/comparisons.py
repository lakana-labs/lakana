"""Finding the comparison tables of a model: what `lakana.compare` and `compare_groups` wrote.

A team compares Champion with Challenger, or the groups of an A/B test, in an asset of its own:
it calls `lakana.compare` (`lakana.evaluation`) or `lakana.compare_groups` (`lakana.ab_compare`)
on a prediction table and writes the answer to a table. The server runs no comparison and keeps
no record of which tables hold one. `find_comparisons` finds them by lineage and shape: it walks
down from the model, at most `COMPARISON_DEPTH` assets, as the reader, through the metadata
graph (`GraphService.lineage`), and keeps each table whose columns (`table_columns`) hold every
output column one of the two helpers promises.

**What a reader learns.** The walk is the graph's, as the reader, so it never reaches or goes
through a node the reader may not see, and a hidden table is neither listed nor counted towards
`MAX_COMPARISON_TABLES`. The columns come from `table_columns`, the catalog's index of each
table's schema: no data is read. A team table that happens to hold the same columns is listed
too; the reader may read it, so nothing is shown that the catalog does not already show.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.graph_model import (
    MAX_GRAPH_PAGE,
    LineageWay,
    NodeKind,
    table_part,
)
from lakana_core.catalog.graph_service import GraphService
from lakana_core.identifiers import TableRef
from lakana_core.models import TableColumn

METRICS_COLUMNS = frozenset({"prediction", "metric", "value", "rows"})
"""The columns `lakana.compare` adds after its `by` columns (`lakana.evaluation.OUTPUT_COLUMNS`)."""

GROUPS_COLUMNS = frozenset(
    {"rows", "open", "missing", "value", "difference", "lower", "upper", "relative", "state"}
)
"""The columns `lakana.compare_groups` adds after its group and `by` columns
(`lakana.ab_compare.OUTPUT_COLUMNS`)."""

KINDS = ("metrics", "groups")
"""The kinds of comparison table: ``metrics`` (`lakana.compare`) and ``groups``
(`lakana.compare_groups`); an open list that a later release may extend."""

MAX_COMPARISON_TABLES = 50
"""The most tables downstream of a model whose columns one search examines."""

COMPARISON_DEPTH = 2
"""How many assets down from the model the search walks: a scoring asset, then a comparing one."""


@dataclass(frozen=True, kw_only=True)
class ComparisonTable:
    """A table that holds a comparison of a model's predictions.

    Parameters
    ----------
    table
        Its dotted name.
    kind
        ``metrics`` or ``groups`` (`KINDS`).
    by
        The columns it is grouped by: every column outside the kind's output columns, in the
        table's schema order. For ``groups`` the group column is among them.
    columns
        All its columns, in schema order.
    """

    table: str
    kind: str
    by: tuple[str, ...]
    columns: tuple[str, ...]


class ComparisonPage(NamedTuple):
    """One page of a model's comparison tables.

    Parameters
    ----------
    items
        The tables of this page, by name.
    next_cursor
        The cursor of the next page; `None` on the last.
    truncated
        Whether more tables lay downstream than the search examined (`MAX_COMPARISON_TABLES`).
    """

    items: list[ComparisonTable]
    next_cursor: str | None
    truncated: bool


def shape_of(columns: tuple[str, ...]) -> ComparisonTable | None:
    """Read which helper's output a table's columns hold, without its name.

    Parameters
    ----------
    columns
        The table's columns, in schema order.

    Returns
    -------
    ComparisonTable or None
        The table's kind, `by` and columns, with an empty name; `None` when the columns hold
        neither shape. A table that holds both is ``groups``: `compare_groups`'s columns are
        the stricter promise.
    """
    names = set(columns)
    for kind, promised in (("groups", GROUPS_COLUMNS), ("metrics", METRICS_COLUMNS)):
        if promised <= names:
            by = tuple(name for name in columns if name not in promised)
            return ComparisonTable(table="", kind=kind, by=by, columns=columns)
    return None


def _downstream_tables(
    graph: GraphService, p: PrincipalRef, environment: str, model: TableRef
) -> list[tuple[int, str, str]]:
    """Walk down from a model as the reader, and keep the tables that are not artifacts.

    Parameters
    ----------
    graph
        The metadata graph.
    p
        The reader.
    environment
        The model's environment.
    model
        The model.

    Returns
    -------
    list
        ``(distance, dotted name, node id)`` of each table the reader may see, nearest first,
        then by name; the model itself is not among them.
    """
    found: list[tuple[int, str, str]] = []
    cursor: str | None = None
    while True:
        page = graph.lineage(
            p,
            environment,
            model.dotted(),
            direction=LineageWay.DOWNSTREAM,
            depth=COMPARISON_DEPTH,
            limit=MAX_GRAPH_PAGE,
            cursor=cursor,
        )
        found.extend(
            (node.distance, node.name, node.id)
            for node in page.nodes
            if node.kind is NodeKind.TABLE and node.distance > 0 and node.table_type != "artifact"
        )
        if page.next_cursor is None:
            return sorted(found)
        cursor = page.next_cursor


def find_comparisons(
    graph: GraphService,
    session: Session,
    p: PrincipalRef,
    environment: str,
    model: TableRef,
) -> tuple[list[ComparisonTable], bool]:
    """Find the tables downstream of a model that hold a comparison, as the reader sees them.

    The caller checks that the reader may read the model first; this walks from it.

    Parameters
    ----------
    graph
        The metadata graph, which decides what the reader may see.
    session
        Database session, for the tables' columns.
    p
        The reader.
    environment
        The model's environment.
    model
        The model.

    Returns
    -------
    tuple
        The comparison tables, by name, and whether the search stopped at
        `MAX_COMPARISON_TABLES` with more tables left downstream.

    Raises
    ------
    lakana_core.errors.GraphBusyError
        If the walk ran past the graph's time budget.
    """
    tables = _downstream_tables(graph, p, environment, model)
    examined = tables[:MAX_COMPARISON_TABLES]
    ids = {table_part(node_id): name for _, name, node_id in examined}
    columns: dict[str, list[str]] = {name: [] for name in ids.values()}
    rows = session.execute(
        select(TableColumn.table_id, TableColumn.name)
        .where(TableColumn.table_id.in_(ids))
        .order_by(TableColumn.table_id, TableColumn.position)
    )
    for table_id, column in rows:
        columns[ids[table_id]].append(column)
    found: list[ComparisonTable] = []
    for name in sorted(columns):
        shape = shape_of(tuple(columns[name]))
        if shape is not None:
            found.append(
                ComparisonTable(table=name, kind=shape.kind, by=shape.by, columns=shape.columns)
            )
    return found, len(tables) > MAX_COMPARISON_TABLES
