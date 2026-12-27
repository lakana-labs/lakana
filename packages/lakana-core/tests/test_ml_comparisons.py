"""Finding a model's comparison tables by lineage and shape (M8 slice 7, D5)."""

from __future__ import annotations

import ast
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from core_test_helpers import _prepared_catalog
from graph_test_helpers import Grants, point
from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.catalog.graph_service import GraphService
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.ml.comparisons import (
    GROUPS_COLUMNS,
    MAX_COMPARISON_TABLES,
    METRICS_COLUMNS,
    ComparisonTable,
    find_comparisons,
)
from lakana_core.models import (
    Environment,
    Namespace,
    Repository,
    RepositoryKind,
    Table,
    TableColumn,
    TableType,
)

_GOLD = NamespacePath.from_parts(["gold"])
_MODEL = TableRef("dev", _GOLD, "churn_model")
_METRICS = ("prediction", "metric", "value", "rows")
_GROUPS = ("rows", "open", "missing", "value", "difference", "lower", "upper", "relative", "state")
_SDK = Path(__file__).resolve().parents[2] / "lakana" / "src" / "lakana"


@dataclass
class World:
    """An environment with a model, the tables around it, and a way to deploy assets.

    Parameters
    ----------
    session
        Database session.
    env_id
        The id of `dev`.
    namespace_id
        The id of `gold`.
    reader
        The principal that reads.
    """

    session: Session
    env_id: uuid.UUID
    namespace_id: uuid.UUID
    reader: PrincipalRef

    def table(
        self, name: str, columns: tuple[str, ...], kind: TableType = TableType.ICEBERG
    ) -> None:
        """Add a table of `gold` with its columns, as the catalog indexes them.

        Parameters
        ----------
        name
            Its name in `gold`.
        columns
            Its columns, in schema order.
        kind
            Its type.
        """
        table_id = uuid.uuid4()
        self.session.add(
            Table(id=table_id, namespace_id=self.namespace_id, name=name, table_type=kind)
        )
        self.session.flush()
        for position, column in enumerate(columns):
            self.session.add(
                TableColumn(
                    id=uuid.uuid4(),
                    table_id=table_id,
                    name=column,
                    type="string",
                    position=position,
                )
            )
        self.session.flush()

    def deploy(self, assets: list[dict[str, Any]]) -> None:
        """Deploy one repository whose manifest holds `assets`.

        Parameters
        ----------
        assets
            Its asset entries.
        """
        repo = Repository(
            id=uuid.uuid4(), name=uuid.uuid4().hex[:8], kind=RepositoryKind.HTTPS, url="https://h/a"
        )
        self.session.add(repo)
        self.session.flush()
        point(self.session, self.env_id, repo, {"version": 13, "assets": assets})
        self.session.commit()


def _sql(table: str, *reads: str) -> dict[str, Any]:
    """Build a SQL asset's entry that builds `gold.<table>` from `gold.<reads>`.

    Parameters
    ----------
    table
        The table it builds, in `gold`.
    *reads
        The tables it reads, in `gold`.

    Returns
    -------
    dict
        The entry.
    """
    return {
        "table": f"gold.{table}",
        "kind": "sql",
        "path": f"assets/{table}.sql",
        "references": [f"gold.{r}" for r in reads],
        "metadata": {"owner": "ml-team"},
    }


def _scoring(table: str) -> dict[str, Any]:
    """Build a Python asset's entry that scores with the model into `gold.<table>`.

    Parameters
    ----------
    table
        The prediction table, in `gold`.

    Returns
    -------
    dict
        The entry.
    """
    return {
        "table": f"gold.{table}",
        "kind": "python",
        "path": f"assets/{table}.py",
        "inputs": {"model": _MODEL.dotted(), "rows": "gold.customers"},
        "metadata": {"owner": "ml-team"},
    }


_TRAINER = {
    "table": _MODEL.dotted(),
    "kind": "python",
    "path": "assets/churn_model.py",
    "inputs": {"rows": "gold.customers"},
    "output": "model",
}


@pytest.fixture
def world(session: Session, tmp_path: Path, principal: PrincipalRef) -> World:
    """Provide `dev` with the model `gold.churn_model`, its training table and a scoring table.

    Parameters
    ----------
    session
        Database session.
    tmp_path
        The environment's storage.
    principal
        The reader.

    Returns
    -------
    World
        The world; `gold.churn_scores` is the model's prediction table.
    """
    _prepared_catalog(session, tmp_path, AllowAllAuthorization(), namespaces=[_GOLD])
    env_id = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
    namespace_id = session.scalars(
        select(Namespace.id).where(
            Namespace.environment_id == env_id, Namespace.path == _GOLD.joined()
        )
    ).one()
    found = World(session, env_id, namespace_id, principal)
    found.table("churn_model", (), TableType.ARTIFACT)
    found.table("customers", ("customer_id", "plan"))
    found.table("churn_scores", ("customer_id", "model_pointer", "score", "churned"))
    return found


def _find(world: World, grants: Grants | None = None) -> tuple[list[ComparisonTable], bool]:
    """Find the model's comparison tables as a reader with `grants`.

    Parameters
    ----------
    world
        The world.
    grants
        What the reader may do; everything when `None`.

    Returns
    -------
    tuple
        `find_comparisons`'s answer.
    """
    authz = grants or Grants()
    graph = GraphService(world.session, authz, "en")
    return find_comparisons(graph, world.session, world.reader, "dev", _MODEL)


def test_a_compare_table_two_assets_down_is_found_as_metrics(world: World) -> None:
    world.table("churn_comparison", ("model_pointer", *_METRICS))
    world.deploy([_TRAINER, _scoring("churn_scores"), _sql("churn_comparison", "churn_scores")])
    assert _find(world) == (
        [
            ComparisonTable(
                table="gold.churn_comparison",
                kind="metrics",
                by=("model_pointer",),
                columns=("model_pointer", *_METRICS),
            )
        ],
        False,
    )


def test_a_compare_groups_table_is_found_as_groups_with_its_group_column(world: World) -> None:
    world.table("churn_ab_result", ("segment", "ab_group", *_GROUPS))
    world.deploy([_TRAINER, _scoring("churn_scores"), _sql("churn_ab_result", "churn_scores")])
    tables, truncated = _find(world)
    assert (tables, truncated) == (
        [
            ComparisonTable(
                table="gold.churn_ab_result",
                kind="groups",
                by=("segment", "ab_group"),
                columns=("segment", "ab_group", *_GROUPS),
            )
        ],
        False,
    )


def test_a_table_with_both_shapes_is_listed_once_as_groups(world: World) -> None:
    world.table("both", ("ab_group", "prediction", "metric", *_GROUPS))
    world.deploy([_TRAINER, _scoring("churn_scores"), _sql("both", "churn_scores")])
    tables, _ = _find(world)
    assert [(t.table, t.kind, t.by) for t in tables] == [
        ("gold.both", "groups", ("ab_group", "prediction", "metric"))
    ]


def test_a_table_without_every_promised_column_is_not_listed(world: World) -> None:
    world.table("almost", ("model_pointer", "metric", "value", "rows"))
    world.deploy([_TRAINER, _scoring("churn_scores"), _sql("almost", "churn_scores")])
    assert _find(world) == ([], False)


def test_a_table_the_caller_may_not_read_is_not_listed_or_counted(world: World) -> None:
    world.table("hidden_comparison", ("model_pointer", *_METRICS))
    world.table("churn_comparison", ("model_pointer", *_METRICS))
    fillers = [f"filler_{i:02}" for i in range(MAX_COMPARISON_TABLES - 2)]
    for name in fillers:
        world.table(name, ("customer_id",))
    world.deploy(
        [
            _TRAINER,
            _scoring("churn_scores"),
            _sql("hidden_comparison", "churn_scores"),
            _sql("churn_comparison", "churn_scores"),
            *(_sql(name, "churn_scores") for name in fillers),
        ]
    )
    readable = {
        _MODEL.dotted(),
        "gold.churn_scores",
        "gold.churn_comparison",
        *(f"gold.{n}" for n in fillers),
    }
    tables, truncated = _find(world, Grants(tables=readable))
    # Fifty readable tables lie downstream; the hidden one would make fifty-one.
    assert ([t.table for t in tables], truncated) == (["gold.churn_comparison"], False)
    _, everyone_truncated = _find(world)
    assert everyone_truncated


def test_a_comparison_behind_a_prediction_table_the_caller_may_not_read_is_not_found(
    world: World,
) -> None:
    world.table("churn_comparison", ("model_pointer", *_METRICS))
    world.deploy([_TRAINER, _scoring("churn_scores"), _sql("churn_comparison", "churn_scores")])
    readable = {_MODEL.dotted(), "gold.churn_comparison"}
    assert _find(world, Grants(tables=readable)) == ([], False)


def test_a_reader_without_the_environment_walks_nothing(world: World) -> None:
    world.table("churn_comparison", ("model_pointer", *_METRICS))
    world.deploy([_TRAINER, _scoring("churn_scores"), _sql("churn_comparison", "churn_scores")])
    assert _find(world, Grants(environment=False)) == ([], False)


def test_the_walk_stops_at_depth_two(world: World) -> None:
    world.table("churn_comparison", ("model_pointer", *_METRICS))
    world.table("far_comparison", ("model_pointer", *_METRICS))
    world.deploy(
        [
            _TRAINER,
            _scoring("churn_scores"),
            _sql("churn_comparison", "churn_scores"),
            _sql("far_comparison", "churn_comparison"),
        ]
    )
    tables, _ = _find(world)
    assert [t.table for t in tables] == ["gold.churn_comparison"]


def test_more_than_fifty_tables_says_truncated(world: World) -> None:
    names = [f"cmp_{i:02}" for i in range(MAX_COMPARISON_TABLES + 1)]
    for name in names:
        world.table(name, ("model_pointer", *_METRICS))
    world.deploy([_TRAINER, _scoring("churn_scores"), *(_sql(n, "churn_scores") for n in names)])
    tables, truncated = _find(world)
    # The prediction table is examined first (it is nearer), so 49 comparison tables fit.
    assert truncated
    assert [t.table for t in tables] == [f"gold.{n}" for n in names[: MAX_COMPARISON_TABLES - 1]]


def _output_columns(module: str) -> frozenset[str]:
    """Read a helper module's `OUTPUT_COLUMNS` from its source, without importing the SDK.

    Parameters
    ----------
    module
        The module's file name in the SDK's package.

    Returns
    -------
    frozenset
        Its output columns.

    Raises
    ------
    AssertionError
        If the module assigns no `OUTPUT_COLUMNS`.
    """
    tree = ast.parse((_SDK / module).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "OUTPUT_COLUMNS" for t in node.targets
        ):
            return frozenset(ast.literal_eval(node.value))
    raise AssertionError(f"{module} has no OUTPUT_COLUMNS")


@pytest.mark.source_scan
def test_shapes_match_the_sdk_output_columns() -> None:
    assert _output_columns("evaluation.py") == METRICS_COLUMNS
    assert _output_columns("ab_compare.py") == GROUPS_COLUMNS


def test_the_nearest_tables_are_examined_first(world: World) -> None:
    # The prediction table sorts after every comparison table by name, yet it is nearer, so it
    # takes one of the fifty places and only 49 comparison tables are examined.
    world.table("zz_scores", ("customer_id", "model_pointer", "score"))
    names = [f"a_cmp_{i:02}" for i in range(MAX_COMPARISON_TABLES)]
    for name in names:
        world.table(name, ("model_pointer", *_METRICS))
    world.deploy([_TRAINER, _scoring("zz_scores"), *(_sql(n, "zz_scores") for n in names)])
    tables, truncated = _find(world)
    assert truncated
    assert [t.table for t in tables] == [f"gold.{n}" for n in names[: MAX_COMPARISON_TABLES - 1]]


def test_a_model_downstream_is_not_examined(world: World) -> None:
    # A model trained on the predictions is an artifact: it holds no columns and takes no place
    # among the fifty, so 49 comparison tables and the prediction table fit without a cut.
    world.table("aa_model", (), TableType.ARTIFACT)
    names = [f"cmp_{i:02}" for i in range(MAX_COMPARISON_TABLES - 1)]
    for name in names:
        world.table(name, ("model_pointer", *_METRICS))
    stacked = {
        "table": "gold.aa_model",
        "kind": "python",
        "path": "assets/aa_model.py",
        "inputs": {"rows": "gold.churn_scores"},
        "output": "model",
    }
    world.deploy(
        [_TRAINER, _scoring("churn_scores"), stacked, *(_sql(n, "churn_scores") for n in names)]
    )
    tables, truncated = _find(world)
    assert ([t.table for t in tables], truncated) == ([f"gold.{n}" for n in names], False)
