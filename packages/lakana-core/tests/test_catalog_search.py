"""Search across tables, columns, descriptions, runs and principals, and what a caller may see."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Generator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from core_test_helpers import FakeColumnCatalog, _config
from pyiceberg.schema import Schema
from pyiceberg.types import LongType, NestedField, StringType
from sqlalchemy import Select, event, select, text, update
from sqlalchemy.orm import Session

from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.catalog import search as search_module
from lakana_core.catalog.glossary import write_glossary
from lakana_core.catalog.glossary_read import GlossaryService
from lakana_core.catalog.json_schema import ColumnSpec
from lakana_core.catalog.search import CatalogSearch, SearchHit, SearchKind, SearchKinds
from lakana_core.catalog.service import CatalogService
from lakana_core.errors import NotFoundError, ValidationError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.grants.service import GrantService
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    ColumnDescription,
    DeclaredMeasure,
    Environment,
    JobVersion,
    Namespace,
    Principal,
    PrincipalType,
    Repository,
    RepositoryKind,
    Run,
    RunKind,
    RunStatus,
    Table,
    TableType,
    TextTranslation,
)
from lakana_core.pagination import Page
from lakana_core.policy.column_masks import ColumnMaskService

_SILVER = NamespacePath.from_parts(["silver"])
_GOLD = NamespacePath.from_parts(["gold"])


def _schema(*names: str) -> Schema:
    """Build a schema of one long column per name.

    Parameters
    ----------
    *names
        The column names.

    Returns
    -------
    Schema
        The schema; the second column is a string.
    """
    return Schema(
        *(
            NestedField(i + 1, n, LongType() if i == 0 else StringType(), required=False)
            for i, n in enumerate(names)
        )
    )


def _person(session: Session, name: str, kind: PrincipalType = PrincipalType.USER) -> PrincipalRef:
    """Persist a principal.

    Parameters
    ----------
    session
        Database session.
    name
        Its name.
    kind
        Its type.

    Returns
    -------
    PrincipalRef
        A reference to the row.
    """
    ref = PrincipalRef(id=uuid.uuid4(), name=name, type=kind)
    session.add(Principal(id=ref.id, type=kind, name=name, is_active=True))
    session.commit()
    return ref


class World:
    """The fixture's catalog, callers and search services.

    Attributes
    ----------
    session
        Database session.
    catalog
        An allow-all catalog that built the tables.
    admin
        The principal that built them.
    alice
        May read `silver.orders` and nothing else.
    bob
        May read everything in `dev`.
    root
        Holds the ADMIN role on the instance.
    """

    def __init__(self, session: Session, catalog: CatalogService, admin: PrincipalRef) -> None:
        """Build the world.

        Parameters
        ----------
        session
            Database session.
        catalog
            An allow-all catalog with `dev`.
        admin
            The principal that builds the tables.
        """
        self.session = session
        self.catalog = catalog
        self.admin = admin
        self.alice = _person(session, "alice")
        self.bob = _person(session, "bob")
        self.root = _person(session, "root")
        grants = GrantService(session, AllowAllAuthorization())
        grants.grant(
            admin,
            principal="alice",
            role=Role.VIEWER,
            kind=SecurableKind.TABLE,
            environment="dev",
            namespace="silver",
            table="orders",
        )
        grants.grant(
            admin,
            principal="bob",
            role=Role.VIEWER,
            kind=SecurableKind.ENVIRONMENT,
            environment="dev",
        )
        grants.grant(admin, principal="root", role=Role.ADMIN, kind=SecurableKind.INSTANCE)

    def search(
        self,
        who: PrincipalRef,
        q: str,
        *,
        kind: SearchKind | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ) -> Page[SearchHit]:
        """Search `dev` as a caller, under the real grants.

        Parameters
        ----------
        who
            The caller.
        q
            The query.
        kind
            Only this kind.
        limit
            The page size.
        cursor
            The `next_cursor` of the page before.

        Returns
        -------
        Page of SearchHit
            The page.
        """
        return CatalogSearch(self.session, GrantAuthorization(self.session)).search(
            who, "dev", q, kind=kind, limit=limit, cursor=cursor
        )

    def kinds(self, who: PrincipalRef, q: str, *, per_kind: int = 5) -> SearchKinds:
        """Count the hits per kind in `dev` as a caller, under the real grants.

        Parameters
        ----------
        who
            The caller.
        q
            The query.
        per_kind
            Hits to keep of each kind.

        Returns
        -------
        SearchKinds
            The groups.
        """
        return CatalogSearch(self.session, GrantAuthorization(self.session)).kinds(
            who, "dev", q, per_kind=per_kind
        )

    def names(self, who: PrincipalRef, q: str, *, kind: SearchKind | None = None) -> list[str]:
        """Search and list the display names of the hits in order.

        Parameters
        ----------
        who
            The caller.
        q
            The query.
        kind
            Only this kind.

        Returns
        -------
        list of str
            ``kind:name`` of each hit.
        """
        return [f"{h.kind}:{h.name}" for h in self.search(who, q, kind=kind).items]


@pytest.fixture
def world(
    session: Session, catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> World:
    """Provide `dev` with `silver.orders` and `silver.payroll`, and three callers.

    Parameters
    ----------
    session
        Database session.
    catalog
        An allow-all catalog.
    principal
        The principal that builds the tables.
    tmp_path
        The storage root.

    Returns
    -------
    World
        The fixture.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_table(
        principal, TableRef("dev", _SILVER, "orders"), schema=_schema("order_id", "status")
    )
    catalog.create_table(
        principal, TableRef("dev", _SILVER, "payroll"), schema=_schema("employee", "salary")
    )
    for row in session.scalars(select(Table)):
        row.description_project = {
            "orders": "Purchases by customers",
            "payroll": "Confidential salary data",
        }[row.name]
    session.commit()
    return World(session, catalog, principal)


def test_two_callers_with_different_rights_see_different_tables_and_columns(world: World) -> None:
    assert world.names(world.alice, "o") == [
        "table:silver.orders",
        "column:silver.orders.order_id",
    ]
    assert world.names(world.bob, "o") == [
        "table:silver.orders",
        "column:silver.orders.order_id",
        "table:silver.payroll",
        "column:silver.payroll.employee",
    ]


def test_what_a_caller_may_not_read_never_appears_not_even_in_a_snippet(world: World) -> None:
    for query in ("salary", "payroll", "employee", "confidential"):
        page = world.search(world.alice, query)
        assert page.items == []
        assert page.next_cursor is None
    visible = world.search(world.alice, "customers").items
    assert [h.name for h in visible] == ["silver.orders"]
    assert visible[0].matched == "description"
    assert visible[0].snippet == "Purchases by customers"
    assert "salary" not in repr(world.search(world.alice, "s").items)
    assert [h.name for h in world.search(world.bob, "salary").items] == [
        "silver.payroll.salary",
        "silver.payroll",
    ]


def test_a_name_in_any_case_matches_by_the_name_or_the_qualified_name(world: World) -> None:
    assert world.names(world.bob, "SILVER.ORD") == ["table:silver.orders"]
    assert world.names(world.bob, "PAYROLL", kind=SearchKind.TABLE) == ["table:silver.payroll"]


def test_the_edited_description_is_shown_and_searched_instead_of_the_project_text(
    world: World,
) -> None:
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.description_edited = "Edited text about shipping"
    world.session.commit()

    assert world.names(world.bob, "customers") == []
    hit = world.search(world.bob, "shipping").items[0]
    assert (hit.name, hit.matched, hit.snippet) == (
        "silver.orders",
        "description",
        "Edited text about shipping",
    )


def test_a_column_matches_its_description_and_a_dropped_columns_text_does_not(
    world: World,
) -> None:
    orders = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    world.session.add_all(
        [
            ColumnDescription(
                id=uuid.uuid4(),
                table_id=orders.id,
                column="status",
                description_project="Where the parcel is",
                description_edited=None,
            ),
            ColumnDescription(
                id=uuid.uuid4(),
                table_id=orders.id,
                column="gone",
                description_project="Where the parcel was",
            ),
        ]
    )
    world.session.commit()

    page = world.search(world.alice, "parcel")

    assert [(h.kind, h.name, h.matched, h.snippet) for h in page.items] == [
        ("column", "silver.orders.status", "description", "Where the parcel is")
    ]
    assert page.items[0].column_type == "string"


def test_a_long_description_gives_a_snippet_of_at_most_160_characters_around_the_hit(
    world: World,
) -> None:
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.description_project = "a" * 300 + " needle " + "b" * 300
    world.session.commit()

    snippet = world.search(world.alice, "needle").items[0].snippet

    assert snippet is not None
    assert len(snippet) <= 160
    assert "needle" in snippet


def test_a_hit_near_the_start_of_a_description_starts_the_snippet_at_the_start(
    world: World,
) -> None:
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.description_project = "needle " + "b" * 300
    world.session.commit()

    snippet = world.search(world.alice, "needle").items[0].snippet

    assert snippet is not None and snippet.startswith("needle")


def test_ranking_is_exact_then_prefix_then_substring_then_description_then_kind(
    world: World,
) -> None:
    catalog, admin = world.catalog, world.admin
    for name in ("sales", "salesforce", "annual_sales"):
        catalog.create_table(admin, TableRef("dev", _GOLD, name), schema=_schema("id", "x"))
    catalog.create_table(admin, TableRef("dev", _GOLD, "kpi"), schema=_schema("sales", "x"))
    row = world.session.scalars(select(Table).where(Table.name == "kpi")).one()
    row.description_project = "Mentions sales"
    world.session.commit()

    assert world.names(world.root, "sales", kind=SearchKind.TABLE) == [
        "table:gold.sales",
        "table:gold.salesforce",
        "table:gold.annual_sales",
        "table:gold.kpi",
    ]
    assert world.names(world.root, "sales", kind=SearchKind.COLUMN) == ["column:gold.kpi.sales"]
    assert world.names(world.root, "sales")[:2] == ["table:gold.sales", "column:gold.kpi.sales"]


def test_percent_and_underscore_and_backslash_in_the_query_match_only_themselves(
    world: World,
) -> None:
    catalog, admin = world.catalog, world.admin
    catalog.create_table(admin, TableRef("dev", _GOLD, "a_b"), schema=_schema("id", "x"))
    catalog.create_table(admin, TableRef("dev", _GOLD, "axb"), schema=_schema("id", "x"))
    catalog.create_table(admin, TableRef("dev", _GOLD, "100x"), schema=_schema("id", "x"))
    # New names may not hold `%`; one stored by an older release still must not widen a search.
    world.session.execute(update(Table).where(Table.name == "100x").values(name="100%"))
    world.session.commit()
    # Nor `\` (#609); a stored one must match only itself.
    catalog.create_table(admin, TableRef("dev", _GOLD, "backslash"), schema=_schema("id", "x"))
    world.session.execute(update(Table).where(Table.name == "backslash").values(name="back\\slash"))
    world.session.commit()

    assert world.names(world.root, "a_b") == ["table:gold.a_b"]
    assert world.names(world.root, "%") == ["table:gold.100%"]
    underscore = world.names(world.root, "_")
    assert "table:gold.a_b" in underscore
    assert "column:silver.orders.order_id" in underscore
    assert "table:gold.axb" not in underscore
    assert "table:silver.payroll" not in underscore
    assert world.names(world.root, "\\") == ["table:gold.back\\slash"]


def test_the_kind_filter_keeps_one_kind(world: World) -> None:
    assert world.names(world.bob, "order", kind=SearchKind.TABLE) == ["table:silver.orders"]
    assert world.names(world.bob, "order", kind=SearchKind.COLUMN) == [
        "column:silver.orders.order_id"
    ]
    assert world.names(world.bob, "order", kind=SearchKind.RUN) == []
    assert world.names(world.bob, "bob", kind=SearchKind.PRINCIPAL) == []


def test_paging_walks_the_results_by_the_cursor(world: World) -> None:
    first = world.search(world.bob, "o", limit=3)
    assert [h.name for h in first.items] == [
        "silver.orders",
        "silver.orders.order_id",
        "silver.payroll",
    ]
    second = world.search(world.bob, "o", limit=3, cursor=first.next_cursor)
    assert ([h.name for h in second.items], second.next_cursor) == (
        ["silver.payroll.employee"],
        None,
    )


def test_a_page_of_hits_neither_repeats_nor_skips_when_a_table_goes_between_pages(
    world: World,
) -> None:
    _zq(world, {"zq_a": 0, "zq_b": 0, "zq_c": 0, "zq_d": 0})
    first = world.search(world.root, "zq", kind=SearchKind.TABLE, limit=2)
    assert [h.name for h in first.items] == ["silver.zq_a", "silver.zq_b"]
    world.session.delete(world.session.scalars(select(Table).where(Table.name == "zq_a")).one())
    world.session.commit()
    second = world.search(
        world.root, "zq", kind=SearchKind.TABLE, limit=2, cursor=first.next_cursor
    )
    assert ([h.name for h in second.items], second.next_cursor) == (
        ["silver.zq_c", "silver.zq_d"],
        None,
    )


def test_paging_never_says_that_a_hit_the_caller_may_not_read_follows(world: World) -> None:
    page = world.search(world.alice, "o", limit=1)
    assert [h.name for h in page.items] == ["silver.orders"]
    assert page.next_cursor is not None
    last = world.search(world.alice, "o", limit=1, cursor=page.next_cursor)
    assert (len(last.items), last.next_cursor) == (1, None)


def test_the_query_and_the_page_are_validated_with_a_message_that_says_what_to_do(
    world: World,
) -> None:
    with pytest.raises(ValidationError, match="between 1 and 200 characters"):
        world.search(world.bob, "   ")
    with pytest.raises(ValidationError, match="between 1 and 200 characters"):
        world.search(world.bob, "x" * 201)
    with pytest.raises(ValidationError, match="limit must be between 1 and 1000"):
        world.search(world.bob, "o", limit=0)
    with pytest.raises(ValidationError, match="limit must be between 1 and 1000"):
        world.search(world.bob, "o", limit=1001)
    with pytest.raises(ValidationError, match="cursor is not valid"):
        world.search(world.bob, "o", cursor="nonsense")
    assert world.search(world.bob, "  order ").items[0].name == "silver.orders"


def test_an_artifact_is_found_by_name_as_the_table_listing_shows_it(world: World) -> None:
    orders = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    world.session.add(
        Table(
            id=uuid.uuid4(),
            namespace_id=orders.namespace_id,
            name="model_weights",
            table_type=TableType.ARTIFACT,
        )
    )
    world.session.commit()

    hits = world.search(world.bob, "weights").items

    assert [(h.kind, h.name, h.table_kind) for h in hits] == [
        ("table", "silver.model_weights", "ARTIFACT")
    ]


def test_a_view_is_found_with_its_columns(world: World) -> None:
    world.catalog.create_or_replace_view(
        world.admin,
        TableRef("dev", _GOLD, "recent"),
        sql="SELECT 1 AS recency",
        references=[],
        columns=[ColumnSpec("recency", "long", True)],
    )

    hits = world.search(world.bob, "recen").items

    assert [(h.kind, h.name, h.table_kind) for h in hits] == [
        ("table", "gold.recent", "VIEW"),
        ("column", "gold.recent.recency", None),
    ]


def _run(
    world: World,
    *,
    job: str | None,
    repository: str = "analytics",
    started_at: datetime | None = None,
) -> Run:
    """Persist a finished run of the repository in `dev`.

    Parameters
    ----------
    world
        The fixture.
    job
        The run's job, or `None` for an ad-hoc run.
    repository
        The repository's name.
    started_at
        When the run started, or `None` for one that has not.

    Returns
    -------
    Run
        The run.
    """
    session = world.session
    environment = session.scalars(select(Environment)).one()
    repo = session.scalars(select(Repository).where(Repository.name == repository)).one_or_none()
    if repo is None:
        repo = Repository(
            id=uuid.uuid4(), name=repository, kind=RepositoryKind.HTTPS, url="https://h/a.git"
        )
        session.add(repo)
        session.flush()
    version = JobVersion(
        id=uuid.uuid4(),
        repository_id=repo.id,
        environment_id=environment.id,
        commit_sha="a" * 40,
        manifest_json={"version": 5, "assets": [], "edges": []},
        code_uri="file:///x",
        code_sha256="0" * 64,
    )
    session.add(version)
    session.flush()
    run = Run(
        id=uuid.uuid4(),
        environment_id=environment.id,
        repository_id=repo.id,
        job_version_id=version.id,
        kind=RunKind.FULL,
        status=RunStatus.SUCCEEDED,
        selection_json={},
        job=job,
        started_at=started_at,
    )
    session.add(run)
    session.commit()
    return run


def test_runs_are_found_by_id_prefix_job_and_repository(world: World) -> None:
    nightly = _run(world, job="nightly-load")
    adhoc = _run(world, job=None, repository="reports")

    by_prefix = world.search(world.bob, str(nightly.id)[:8]).items
    assert [(h.kind, h.run_id, h.matched, h.job, h.repository, h.status) for h in by_prefix] == [
        ("run", nightly.id, "id", "nightly-load", "analytics", "succeeded")
    ]
    assert world.search(world.bob, nightly.id.hex[:6]).items[0].run_id == nightly.id
    assert world.search(world.bob, str(nightly.id)).items[0].run_id == nightly.id
    by_job = world.search(world.bob, "nightly").items
    assert [(h.run_id, h.matched) for h in by_job] == [(nightly.id, "job")]
    by_repository = world.search(world.bob, "report", kind=SearchKind.RUN).items
    assert [(h.run_id, h.matched, h.job) for h in by_repository] == [(adhoc.id, "repository", None)]


def test_a_run_id_needs_four_hex_characters_to_match(world: World) -> None:
    run = _run(world, job="x-load")
    prefix = run.id.hex[:3]

    assert world.search(world.bob, prefix, kind=SearchKind.RUN).items == []
    assert world.search(world.bob, run.id.hex[:4], kind=SearchKind.RUN).items[0].run_id == run.id


def test_runs_need_read_environment(world: World) -> None:
    _run(world, job="nightly-load")

    assert world.search(world.alice, "nightly").items == []
    assert world.search(world.alice, "nightly", kind=SearchKind.RUN).items == []
    assert len(world.search(world.bob, "nightly").items) == 1


def test_a_run_hit_carries_its_start_time(world: World) -> None:
    started = datetime(2026, 11, 3, 4, 5, 6, tzinfo=UTC)
    run = _run(world, job="nightly-load", started_at=started)

    (hit,) = world.search(world.bob, "nightly", kind=SearchKind.RUN).items

    assert hit.run_id == run.id
    assert hit.started_at == started


def test_a_run_not_yet_started_has_no_start_time(world: World) -> None:
    _run(world, job="nightly-load")

    (hit,) = world.search(world.bob, "nightly", kind=SearchKind.RUN).items

    assert hit.started_at is None
    assert all(h.started_at is None for h in world.search(world.bob, "o").items)


def test_a_page_without_runs_asks_no_run_times(world: World) -> None:
    _run(world, job="orders-load", started_at=datetime(2026, 11, 3, tzinfo=UTC))
    statements: list[str] = []

    def _keep(conn: object, cursor: object, statement: str, *args: object) -> None:
        """Record one statement.

        Parameters
        ----------
        conn
            The connection.
        cursor
            The cursor.
        statement
            The SQL.
        *args
            The rest.
        """
        statements.append(statement)

    engine = world.session.get_bind()
    event.listen(engine, "before_cursor_execute", _keep)
    try:
        with_run = world.search(world.bob, "orders")
        times_with_run = sum("started_at" in statement for statement in statements)
        statements.clear()
        without_run = world.search(world.bob, "orders", kind=SearchKind.TABLE)
        times_without_run = sum("started_at" in statement for statement in statements)
    finally:
        event.remove(engine, "before_cursor_execute", _keep)
    assert any(h.kind is SearchKind.RUN for h in with_run.items)
    assert all(h.kind is not SearchKind.RUN for h in without_run.items)
    assert (times_with_run, times_without_run) == (1, 0)


class _SpyAuthz(AllowAllAuthorization):
    """Allow everything and remember that a right was asked.

    Attributes
    ----------
    asked
        Whether `permits` was called.
    """

    def __init__(self) -> None:
        """Start with no call."""
        self.asked = False

    def permits(self, *args: object, **kwargs: object) -> bool:
        """Record the call.

        Parameters
        ----------
        *args
            The arguments.
        **kwargs
            The keyword arguments.

        Returns
        -------
        bool
            Always ``True``.
        """
        self.asked = True
        return True


@pytest.mark.parametrize("char", ["\x00", "\u202e", "\u2028"], ids=["NUL", "U+202E", "U+2028"])
def test_a_search_text_with_a_control_or_format_character_is_refused(
    world: World, char: str
) -> None:
    spy = _SpyAuthz()
    search = CatalogSearch(world.session, spy)

    with pytest.raises(ValidationError, match="control, format or surrogate"):
        search.search(world.bob, "dev", f"ord{char}ers")

    assert not spy.asked


def test_percent_and_underscore_match_themselves(world: World) -> None:
    world.catalog.create_table(
        world.admin, TableRef("dev", _GOLD, "margin_50"), schema=_schema("id", "x")
    )
    world.catalog.create_table(
        world.admin, TableRef("dev", _GOLD, "margin_500"), schema=_schema("id", "x")
    )
    world.session.execute(update(Table).where(Table.name == "margin_50").values(name="margin_50%"))
    world.session.commit()

    assert world.names(world.root, "50%", kind=SearchKind.TABLE) == ["table:gold.margin_50%"]


def test_principals_are_listed_only_to_a_caller_who_may_list_them(world: World) -> None:
    _person(world.session, "etl-bot", PrincipalType.SERVICE_ACCOUNT)

    assert world.names(world.root, "bot") == ["principal:etl-bot"]
    hit = world.search(world.root, "bot").items[0]
    assert (hit.principal, hit.principal_type, hit.matched) == (
        "etl-bot",
        "SERVICE_ACCOUNT",
        "name",
    )
    assert world.names(world.root, "bob", kind=SearchKind.PRINCIPAL) == ["principal:bob"]
    assert world.search(world.bob, "bot").items == []
    assert world.search(world.alice, "bot", kind=SearchKind.PRINCIPAL).items == []


def test_an_environment_that_does_not_exist_is_a_404_for_a_caller_who_may_read_environments(
    session: Session, world: World
) -> None:
    allow = CatalogSearch(session, AllowAllAuthorization())
    with pytest.raises(NotFoundError, match="nope"):
        allow.search(world.admin, "nope", "x")

    grants = CatalogSearch(session, GrantAuthorization(session))
    assert grants.search(world.alice, "nope", "x").items == []


def test_a_search_gives_up_after_looking_at_a_bounded_number_of_matches(world: World) -> None:
    with (
        mock.patch.object(search_module, "MAX_SCANNED", 3),
        mock.patch.object(search_module, "CHUNK", 2),
    ):
        page = world.search(world.bob, "o", limit=5)

    assert [h.name for h in page.items] == [
        "silver.orders",
        "silver.orders.order_id",
        "silver.payroll",
    ]
    assert page.next_cursor is None


def test_a_search_reads_the_ranked_union_once_whatever_the_chunk(world: World) -> None:
    statements: list[str] = []

    def _keep(conn: object, cursor: object, statement: str, *args: object) -> None:
        """Keep one statement.

        Parameters
        ----------
        conn
            The connection.
        cursor
            The cursor.
        statement
            The SQL.
        *args
            The rest.
        """
        statements.append(statement)

    whole = world.search(world.bob, "o", limit=5)
    engine = world.session.get_bind()
    event.listen(engine, "before_cursor_execute", _keep)
    try:
        with mock.patch.object(search_module, "CHUNK", 1):
            page = world.search(world.bob, "o", limit=5)
    finally:
        event.remove(engine, "before_cursor_execute", _keep)
    assert len(page.items) > 1
    assert page == whole
    assert sum("ORDER BY hits.rank" in s for s in statements) == 1


def test_the_authorization_is_asked_once_per_table(world: World) -> None:
    authz = GrantAuthorization(world.session)
    with mock.patch.object(authz, "permits", wraps=authz.permits) as permits:
        CatalogSearch(world.session, authz).search(world.bob, "dev", "o")

    asked = [c.args[1] for c in permits.call_args_list]
    assert asked.count(Action.READ_TABLE) == 2


def _set_model(world: World, name: str, *, kind: str, grain: str) -> None:
    """Write the declared kind and grain on a table's row, as a deploy does.

    Parameters
    ----------
    world
        The fixture.
    name
        The table's name.
    kind
        The declared kind.
    grain
        The declared grain.
    """
    row = world.session.scalars(select(Table).where(Table.name == name)).one()
    row.model_kind = kind
    row.model_grain = grain
    world.session.commit()


def test_a_grain_matches_and_shows_its_snippet(world: World) -> None:
    _set_model(world, "orders", kind="fact", grain="One row per store and calendar day.")
    (hit,) = world.search(world.bob, "calendar day").items
    assert (hit.name, hit.matched, hit.model_kind) == ("silver.orders", "grain", "fact")
    assert "calendar day" in (hit.snippet or "")


def test_a_grain_matches_on_a_table_without_a_description(world: World) -> None:
    _set_model(world, "orders", kind="fact", grain="One row per store and calendar day.")
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.description_project = None
    world.session.commit()
    (hit,) = world.search(world.bob, "calendar day").items
    assert (hit.name, hit.matched) == ("silver.orders", "grain")
    assert hit.snippet == "One row per store and calendar day."


def test_a_name_or_description_match_still_shows_the_kind(world: World) -> None:
    _set_model(world, "orders", kind="fact", grain="One row per order.")
    hit = world.search(world.bob, "orders", kind=SearchKind.TABLE).items[0]
    assert (hit.matched, hit.model_kind) == ("name", "fact")
    assert world.search(world.bob, "customers").items[0].matched == "description"


def test_a_table_without_a_model_has_no_kind(world: World) -> None:
    assert world.search(world.bob, "orders").items[0].model_kind is None


def test_model_kind_keeps_only_tables_of_that_kind(world: World) -> None:
    _set_model(world, "orders", kind="dimension", grain="One row per order.")
    _set_model(world, "payroll", kind="fact", grain="One row per order line.")
    page = CatalogSearch(world.session, AllowAllAuthorization()).search(
        world.admin, "dev", "order", model_kind="dimension"
    )
    assert [h.name for h in page.items] == ["silver.orders"]


def test_a_bad_model_kind_is_refused(world: World) -> None:
    with pytest.raises(ValidationError, match="model_kind must be one of fact, dimension"):
        CatalogSearch(world.session, AllowAllAuthorization()).search(
            world.admin, "dev", "x", model_kind="cube"
        )


def test_the_grain_and_kind_of_a_table_the_reader_may_not_read_never_appear(world: World) -> None:
    _set_model(world, "payroll", kind="fact", grain="One row per secret bonus.")
    _set_model(world, "orders", kind="fact", grain="One row per order; see silver.payroll.")
    assert world.search(world.alice, "secret bonus").items == []
    assert world.search(world.alice, "bonus", kind=SearchKind.TABLE).items == []
    assert world.search(world.alice, "payroll").items[0].name == "silver.orders"
    only = CatalogSearch(world.session, GrantAuthorization(world.session)).search(
        world.alice, "dev", "bonus", model_kind="fact"
    )
    assert only.items == []
    assert [h.name for h in world.search(world.bob, "secret bonus").items] == ["silver.payroll"]


def test_a_column_hit_matches_its_measure_label_and_description(world: World) -> None:
    payroll = world.session.scalars(select(Table).where(Table.name == "payroll")).one()
    namespace = world.session.get(Namespace, payroll.namespace_id)
    assert namespace is not None
    world.session.add(
        DeclaredMeasure(
            id=uuid.uuid4(),
            environment_id=namespace.environment_id,
            table_id=payroll.id,
            column="salary",
            aggregation="sum",
            additivity="additive",
            not_over=[],
            currency="EUR",
            label="Gross pay",
            description="Paid before deductions.",
        )
    )
    world.session.commit()
    (by_label,) = world.search(world.bob, "gross pay").items
    assert (by_label.kind, by_label.name, by_label.matched, by_label.snippet) == (
        "column",
        "silver.payroll.salary",
        "measure",
        "Gross pay",
    )
    (by_description,) = world.search(world.bob, "deductions").items
    assert (by_description.matched, by_description.snippet) == (
        "measure",
        "Paid before deductions.",
    )
    assert world.search(world.alice, "gross pay").items == []
    assert world.search(world.alice, "deductions").items == []


def _translate(
    world: World,
    name: str,
    language: str,
    field: str,
    text: str,
    *,
    subject: str = "table",
    column: str = "",
) -> None:
    """Write one project translation row on a table, as a deploy does, and list its language.

    Parameters
    ----------
    world
        The fixture.
    name
        The table's name.
    language
        The tag.
    field
        ``label``, ``description`` or ``grain``.
    text
        The text.
    subject
        ``table``, ``column`` or ``measure``.
    column
        The column, for a column or a measure.
    """
    row = world.session.scalars(select(Table).where(Table.name == name)).one()
    world.session.add(
        TextTranslation(
            id=uuid.uuid4(),
            table_id=row.id,
            subject=subject,
            name=column,
            language=language,
            field=field,
            text_project=text,
        )
    )
    row.text_languages = sorted({*(row.text_languages or []), language})
    world.session.commit()


def _search(
    world: World, who: PrincipalRef, q: str, languages: tuple[str, ...] = ()
) -> Page[SearchHit]:
    """Search `dev` under the real grants, in the given reader languages.

    Parameters
    ----------
    world
        The fixture.
    who
        The caller.
    q
        The query.
    languages
        The reader's languages.

    Returns
    -------
    Page[SearchHit]
        The page.
    """
    return CatalogSearch(world.session, GrantAuthorization(world.session)).search(
        who, "dev", q, languages=languages
    )


def test_a_label_matches_like_a_name_in_the_main_language(world: World) -> None:
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.label_project = "Revenue"
    world.session.commit()
    (hit,) = _search(world, world.bob, "revenue").items
    assert (hit.name, hit.matched, hit.language, hit.snippet) == (
        "silver.orders",
        "label",
        "en",
        "Revenue",
    )


def test_a_label_says_the_tables_own_main_language_and_ranks_like_a_name(world: World) -> None:
    row = world.session.scalars(select(Table).where(Table.name == "payroll")).one()
    row.label_edited = "Lohn"
    row.text_language = "de"
    world.session.commit()
    search = CatalogSearch(world.session, GrantAuthorization(world.session), main_language="fr")
    (hit,) = search.search(world.bob, "dev", "lohn").items
    assert (hit.matched, hit.language) == ("label", "de")
    world.session.scalars(
        select(Table).where(Table.name == "orders")
    ).one().description_project = "Lohn and more"
    world.session.commit()
    assert [h.name for h in search.search(world.bob, "dev", "lohn").items] == [
        "silver.payroll",
        "silver.orders",
    ]


def test_a_description_match_says_the_main_language_and_a_name_match_none(world: World) -> None:
    (hit,) = _search(world, world.bob, "customers").items
    assert (hit.matched, hit.language) == ("description", "en")
    assert _search(world, world.bob, "payroll").items[0].language is None


def test_a_translated_label_matches_only_in_the_readers_language(world: World) -> None:
    _translate(world, "orders", "fr", "label", "Chiffre d'affaires")
    (hit,) = _search(world, world.bob, "chiffre", ("fr-CH",)).items
    assert (hit.name, hit.matched, hit.language) == ("silver.orders", "label", "fr")
    assert _search(world, world.bob, "chiffre", ("de",)).items == []
    assert _search(world, world.bob, "chiffre").items == []


def test_a_translated_description_and_grain_match_with_a_snippet(world: World) -> None:
    _translate(world, "orders", "fr", "description", "Achats des clients")
    _translate(world, "orders", "fr", "grain", "Une ligne par commande")
    (description,) = _search(world, world.bob, "achats", ("fr",)).items
    assert (description.matched, description.language, description.snippet) == (
        "description",
        "fr",
        "Achats des clients",
    )
    (grain,) = _search(world, world.bob, "par commande", ("fr",)).items
    assert (grain.matched, grain.language) == ("grain", "fr")


def test_an_edited_translation_is_searched_instead_of_the_project_text(world: World) -> None:
    _translate(world, "orders", "fr", "label", "Commandes")
    world.session.execute(update(TextTranslation).values(text_edited="Ventes"))
    world.session.commit()
    assert _search(world, world.bob, "commandes", ("fr",)).items == []
    (hit,) = _search(world, world.bob, "ventes", ("fr",)).items
    assert (hit.snippet, hit.language) == ("Ventes", "fr")


def test_a_table_found_twice_is_one_hit(world: World) -> None:
    _translate(world, "orders", "fr", "label", "Orders")
    page = _search(world, world.bob, "orders", ("fr",))
    tables = [h for h in page.items if h.kind is SearchKind.TABLE]
    assert [(h.name, h.matched, h.language) for h in tables] == [("silver.orders", "name", None)]
    assert page.next_cursor is None


def test_a_better_translated_match_wins_over_a_description_match(world: World) -> None:
    _translate(world, "orders", "fr", "label", "Customers")
    (hit,) = _search(world, world.bob, "customers", ("fr",)).items
    assert (hit.name, hit.matched, hit.language) == ("silver.orders", "label", "fr")


def test_a_repeat_is_not_counted_twice_by_paging(world: World) -> None:
    _translate(world, "orders", "fr", "label", "Orders")
    _translate(world, "orders", "de", "label", "Orders")
    first = _search(world, world.bob, "orders", ("fr", "de"))
    assert [h.name for h in first.items] == ["silver.orders"]
    page = CatalogSearch(world.session, GrantAuthorization(world.session)).search(
        world.bob, "dev", "orders", languages=("fr", "de"), limit=1
    )
    assert ([h.name for h in page.items], page.next_cursor) == (["silver.orders"], None)


def test_a_translated_column_label_and_measure_text_match(world: World) -> None:
    _translate(world, "orders", "fr", "label", "Statut", subject="column", column="status")
    _translate(
        world, "orders", "fr", "label", "Commandes vendues", subject="measure", column="order_id"
    )
    (column,) = _search(world, world.bob, "statut", ("fr",)).items
    assert (column.name, column.matched, column.language) == ("silver.orders.status", "label", "fr")
    (measure,) = _search(world, world.bob, "vendues", ("fr",)).items
    assert (measure.name, measure.matched, measure.language) == (
        "silver.orders.order_id",
        "measure",
        "fr",
    )


def test_a_translated_column_description_matches_and_a_gone_columns_text_does_not(
    world: World,
) -> None:
    _translate(
        world, "orders", "fr", "description", "Où elle en est", subject="column", column="status"
    )
    _translate(world, "orders", "fr", "label", "Disparue", subject="column", column="gone")
    (hit,) = _search(world, world.bob, "elle en", ("fr",)).items
    assert (hit.name, hit.matched, hit.snippet) == (
        "silver.orders.status",
        "description",
        "Où elle en est",
    )
    assert _search(world, world.bob, "disparue", ("fr",)).items == []


def test_a_column_label_in_the_main_language_matches(world: World) -> None:
    world.session.add(
        ColumnDescription(
            id=uuid.uuid4(),
            table_id=world.session.scalars(select(Table.id).where(Table.name == "orders")).one(),
            column="status",
            label_project="State",
        )
    )
    world.session.commit()
    (hit,) = _search(world, world.bob, "state").items
    assert (hit.name, hit.matched, hit.language, hit.snippet) == (
        "silver.orders.status",
        "label",
        "en",
        "State",
    )


def test_a_translated_label_of_a_table_the_reader_cannot_read_is_not_found(world: World) -> None:
    _translate(world, "payroll", "fr", "label", "Salaires secrets")
    page = _search(world, world.alice, "secrets", ("fr",))
    assert page.items == [] and page.next_cursor is None
    assert [h.name for h in _search(world, world.bob, "secrets", ("fr",)).items] == [
        "silver.payroll"
    ]


def test_no_label_or_translation_of_a_hidden_tables_column_appears_not_even_as_a_table(
    world: World,
) -> None:
    payroll = world.session.scalars(select(Table).where(Table.name == "payroll")).one()
    payroll.label_project = "Hidden pay"
    world.session.add(
        ColumnDescription(
            id=uuid.uuid4(), table_id=payroll.id, column="salary", label_project="Hidden wage"
        )
    )
    world.session.commit()
    _translate(world, "payroll", "fr", "label", "Prime cachée", subject="column", column="salary")
    _translate(world, "payroll", "fr", "label", "Bonus caché", subject="measure", column="salary")
    _translate(
        world, "payroll", "fr", "description", "Texte caché", subject="column", column="salary"
    )
    for query in ("hidden", "cachée", "caché", "texte"):
        page = _search(world, world.alice, query, ("fr",))
        assert page.items == [] and page.next_cursor is None, query
    assert "cach" not in repr(_search(world, world.alice, "c", ("fr",)).items)
    assert {h.name for h in _search(world, world.bob, "caché", ("fr",)).items} == {
        "silver.payroll.salary"
    }


def test_a_masked_columns_label_is_found_as_its_name_is(world: World) -> None:
    masks = ColumnMaskService(
        world.session, AllowAllAuthorization(), FakeColumnCatalog(names=["order_id", "status"])
    )
    masks.create(
        world.admin,
        principal="alice",
        environment="dev",
        namespace="silver",
        table="orders",
        column="status",
        expression="NULL",
    )
    _translate(world, "orders", "fr", "label", "Statut", subject="column", column="status")
    assert [h.name for h in _search(world, world.alice, "status").items] == ["silver.orders.status"]
    assert [h.name for h in _search(world, world.alice, "statut", ("fr",)).items] == [
        "silver.orders.status"
    ]


def test_translations_cost_no_statement_per_table(world: World) -> None:
    statements: list[str] = []

    def _count(conn: object, cursor: object, statement: str, *args: object) -> None:
        """Record one statement.

        Parameters
        ----------
        conn
            The connection.
        cursor
            The cursor.
        statement
            The SQL.
        *args
            The rest.
        """
        statements.append(statement)

    engine = world.session.get_bind()
    event.listen(engine, "before_cursor_execute", _count)
    try:
        _search(world, world.bob, "o", ("fr",))
        plain = len(statements)
        _translate(world, "orders", "fr", "label", "Commandes")
        _translate(world, "payroll", "fr", "label", "Paie")
        statements.clear()
        _search(world, world.bob, "o", ("fr",))
    finally:
        event.remove(engine, "before_cursor_execute", _count)
    assert len(statements) == plain


def test_a_leftover_translation_in_the_tables_main_language_is_never_found(world: World) -> None:
    """A row in the main language is a leftover from before it changed; `table show` ignores it."""
    _translate(world, "orders", "de", "label", "Alte Bestellungen")
    _translate(world, "orders", "de", "label", "Alter Status", subject="column", column="status")
    assert len(_search(world, world.bob, "alte", ("de",)).items) == 2
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.text_language = "de"
    row.label_project = "Bestellungen"
    world.session.commit()
    assert _search(world, world.bob, "alte", ("de",)).items == []
    row.text_language = None
    world.session.commit()
    by_instance = CatalogSearch(
        world.session, GrantAuthorization(world.session), main_language="de"
    ).search(world.bob, "dev", "alte", languages=("de",))
    assert by_instance.items == []


def test_of_two_matching_translations_the_readers_first_language_is_shown(world: World) -> None:
    _translate(world, "orders", "fr", "label", "Ventes en France")
    _translate(world, "orders", "de", "label", "Ventes en Allemagne")
    _translate(world, "orders", "fr", "label", "Statut fr", subject="column", column="status")
    _translate(world, "orders", "de", "label", "Statut de", subject="column", column="status")
    for languages, expected in ((("fr", "de"), "fr"), (("de", "fr"), "de")):
        (table,) = _search(world, world.bob, "ventes", languages).items
        assert (table.language, table.snippet) == (
            expected,
            {"fr": "Ventes en France", "de": "Ventes en Allemagne"}[expected],
        )
        (column,) = _search(world, world.bob, "statut", languages).items
        assert column.language == expected


def test_a_regional_tag_and_its_language_are_ordered_by_the_reader_not_by_spelling(
    world: World,
) -> None:
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.text_language = "de"
    world.session.commit()
    _translate(world, "orders", "en-US", "label", "Sales US")
    _translate(world, "orders", "en", "label", "Sales EN")
    (regional,) = _search(world, world.bob, "sales", ("en-US",)).items
    assert regional.language == "en-US"
    (plain,) = _search(world, world.bob, "sales", ("en", "en-US")).items
    assert plain.language == "en"


def test_matched_says_label_when_the_label_decided_the_rank(world: World) -> None:
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.label_project = "Ord"
    world.session.add(
        ColumnDescription(id=uuid.uuid4(), table_id=row.id, column="status", label_project="Stat")
    )
    world.session.commit()
    table = _search(world, world.bob, "ord").items[0]
    assert (table.name, table.matched, table.language, table.snippet) == (
        "silver.orders",
        "label",
        "en",
        "Ord",
    )
    (column,) = _search(world, world.bob, "stat").items
    assert (column.name, column.matched, column.language) == ("silver.orders.status", "label", "en")
    by_name = _search(world, world.bob, "orders").items[0]
    assert (by_name.matched, by_name.language) == ("name", None)


def test_a_hit_says_whether_a_translation_matched(world: World) -> None:
    row = world.session.scalars(select(Table).where(Table.name == "orders")).one()
    row.label_project = "Revenue"
    world.session.commit()
    _translate(world, "orders", "fr", "description", "Chiffre d'affaires")
    _translate(world, "orders", "fr", "label", "Statut", subject="column", column="status")
    (header,) = _search(world, world.bob, "revenue", ("fr",)).items
    assert (header.language, header.translated) == ("en", False)
    (table,) = _search(world, world.bob, "chiffre", ("fr",)).items
    assert (table.language, table.translated) == ("fr", True)
    (column,) = _search(world, world.bob, "statut", ("fr",)).items
    assert (column.language, column.translated) == ("fr", True)
    assert _search(world, world.bob, "payroll").items[0].translated is False


def _glossary(world: World) -> None:
    """Write two terms that both link `silver.orders.status`, one also `silver.payroll`.

    Parameters
    ----------
    world
        The fixture's world.
    """
    repo = Repository(id=uuid.uuid4(), name="shop", kind=RepositoryKind.LOCAL, url="/r")
    world.session.add(repo)
    world.session.flush()
    env_id = world.session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
    term = {"definition": "Where an order stands.", "owner": "ops"}
    glossary = {
        "order_state": {
            **term,
            "name": "Order state",
            "synonyms": ["fulfilment"],
            "links": {"silver.orders": ["status"]},
        },
        "progress": {
            **term,
            "name": "Progress",
            "synonyms": ["fulfilment stage"],
            "links": {"silver.orders": ["status"], "silver.payroll": []},
            "translations": {
                "de": {
                    "name": "Fortschritt",
                    "definition": "Wie weit eine Bestellung ist.",
                    "synonyms": ["Erfüllung"],
                }
            },
        },
    }
    write_glossary(world.session, env_id, repo.id, {"version": 13, "glossary": glossary})
    world.session.commit()


def _environment_reader(world: World, name: str, *tables: str) -> PrincipalRef:
    """Create a caller who may read `dev` and only the given tables of `silver`.

    Parameters
    ----------
    world
        The fixture's world.
    name
        The caller's name.
    *tables
        The tables of `silver` it may read.

    Returns
    -------
    PrincipalRef
        The caller.
    """
    who = _person(world.session, name)
    grants = GrantService(world.session, AllowAllAuthorization())
    grants.grant(
        world.admin,
        principal=name,
        action=Action.READ_ENVIRONMENT,
        kind=SecurableKind.ENVIRONMENT,
        environment="dev",
    )
    for table in tables:
        grants.grant(
            world.admin,
            principal=name,
            action=Action.READ_TABLE,
            kind=SecurableKind.TABLE,
            environment="dev",
            namespace="silver",
            table=table,
        )
    return who


def test_a_synonym_finds_the_term_ranked_and_matched(world: World) -> None:
    _glossary(world)
    hits = world.search(world.bob, "fulfilment", kind=SearchKind.TERM).items
    assert [(h.name, h.matched, h.term, h.repository, h.snippet) for h in hits] == [
        ("order_state", "synonym", "order_state", "shop", "fulfilment"),
        ("progress", "synonym", "progress", "shop", "fulfilment stage"),
    ]
    assert {(h.kind, h.language, h.translated) for h in hits} == {(SearchKind.TERM, None, False)}
    by_definition = world.search(world.bob, "stands", kind=SearchKind.TERM).items
    assert {(h.matched, h.snippet) for h in by_definition} == {
        ("definition", "Where an order stands.")
    }
    (by_name,) = world.search(world.bob, "order state", kind=SearchKind.TERM).items
    assert (by_name.name, by_name.matched, by_name.snippet) == (
        "order_state",
        "name",
        "Order state",
    )
    (by_key,) = world.search(world.bob, "order_state", kind=SearchKind.TERM).items
    assert by_key.matched == "name"


def test_a_name_wins_a_tie_with_a_synonym_and_ranks_before_a_definition(world: World) -> None:
    _glossary(world)
    hits = world.search(world.bob, "progress", kind=SearchKind.TERM).items
    assert [(h.name, h.matched) for h in hits] == [("progress", "name")]
    ordered = world.search(world.bob, "order", kind=SearchKind.TERM).items
    assert [(h.name, h.matched) for h in ordered] == [
        ("order_state", "name"),
        ("progress", "definition"),
    ]


def test_a_term_finds_its_column_once_and_only_for_a_reader_of_the_table(world: World) -> None:
    _glossary(world)
    bob = world.search(world.bob, "fulfilment").items
    assert [(h.kind, h.name, h.matched, h.term) for h in bob] == [
        ("column", "silver.orders.status", "term", "order_state"),
        ("term", "order_state", "synonym", "order_state"),
        ("table", "silver.payroll", "term", "progress"),
        ("term", "progress", "synonym", "progress"),
    ]
    column, _, table, _ = bob
    assert (column.snippet, column.column_type, column.language) == ("fulfilment", "string", None)
    assert (table.snippet, table.table_kind, table.translated) == (
        "fulfilment stage",
        "TABLE",
        False,
    )
    assert world.search(world.alice, "fulfilment").items == []
    dave = _environment_reader(world, "dave", "orders")
    seen = [(h.kind, h.name) for h in world.search(dave, "fulfilment").items]
    assert seen == [
        ("column", "silver.orders.status"),
        ("term", "order_state"),
        ("term", "progress"),
    ]


def test_a_term_found_table_keeps_its_own_better_match_and_the_kind_filters(world: World) -> None:
    _glossary(world)
    assert world.names(world.bob, "fulfilment", kind=SearchKind.TABLE) == ["table:silver.payroll"]
    assert world.names(world.bob, "fulfilment", kind=SearchKind.COLUMN) == [
        "column:silver.orders.status"
    ]
    assert world.names(world.bob, "progress", kind=SearchKind.TABLE) == ["table:silver.payroll"]
    search = CatalogSearch(world.session, GrantAuthorization(world.session))
    assert search.search(world.bob, "dev", "fulfilment", model_kind="fact").items == []
    world.session.execute(update(Table).where(Table.name == "payroll").values(model_kind="fact"))
    world.session.commit()
    (fact,) = search.search(world.bob, "dev", "fulfilment", model_kind="fact").items
    assert (fact.name, fact.matched, fact.term, fact.model_kind) == (
        "silver.payroll",
        "term",
        "progress",
        "fact",
    )


def test_translated_synonyms_match_only_in_the_reader_language(world: World) -> None:
    _glossary(world)
    search = CatalogSearch(world.session, GrantAuthorization(world.session))
    german = search.search(
        world.bob, "dev", "Erfüllung", kind=SearchKind.TERM, languages=("de-AT",)
    )
    assert [(h.name, h.matched, h.language, h.translated) for h in german.items] == [
        ("progress", "synonym", "de", True)
    ]
    assert search.search(world.bob, "dev", "Erfüllung", kind=SearchKind.TERM).items == []
    found = search.search(world.bob, "dev", "Erfüllung", languages=("de",)).items
    assert [(h.kind, h.name, h.matched, h.term) for h in found if h.kind != "term"] == [
        ("table", "silver.payroll", "term", "progress"),
        ("column", "silver.orders.status", "term", "progress"),
    ]
    assert search.search(world.bob, "dev", "Erfüllung").items == []


def test_a_translated_synonym_matches_exactly_when_the_term_shows_it(world: World) -> None:
    _glossary(world)
    search = CatalogSearch(world.session, GrantAuthorization(world.session))
    terms = GlossaryService(world.session, GrantAuthorization(world.session))
    for languages, shown in ((("de", "en"), True), (("en", "de"), False), (("fr", "de"), True)):
        hits = search.search(world.bob, "dev", "Erfüllung", languages=languages).items
        synonyms = terms.get(world.bob, "dev", "progress", languages=languages).synonyms
        assert ("Erfüllung" in synonyms) is shown, languages
        assert bool(hits) is shown, languages


def test_a_translated_name_or_definition_finds_the_term_in_the_reader_language(
    world: World,
) -> None:
    _glossary(world)
    search = CatalogSearch(world.session, GrantAuthorization(world.session))
    german = ("de",)
    (name,) = search.search(
        world.bob, "dev", "fortschritt", kind=SearchKind.TERM, languages=german
    ).items
    assert (name.name, name.matched, name.snippet, name.language) == (
        "progress",
        "name",
        "Fortschritt",
        "de",
    )
    (definition,) = search.search(
        world.bob, "dev", "bestellung", kind=SearchKind.TERM, languages=german
    ).items
    assert (definition.matched, definition.language, definition.translated) == (
        "definition",
        "de",
        True,
    )
    by_name = search.search(world.bob, "dev", "fortschritt", languages=german).items
    assert {(h.kind, h.matched) for h in by_name} == {
        ("term", "name"),
        ("table", "term"),
        ("column", "term"),
    }
    assert search.search(world.bob, "dev", "fortschritt").items == []


def test_a_translated_name_the_term_view_does_not_show_does_not_match(world: World) -> None:
    """#445: with languages de, fr the term shows the main-language name (de has a definition).

    The fr name is in a language the view does not show it in, so it finds neither the term nor
    the tables and columns the term links; in fr alone it is the shown name and matches.
    """
    term = _linked("Net revenue", [], {"silver.orders": ["status"]})
    term["translations"] = {
        "de": {"definition": "Umsatz nach Abzug."},
        "fr": {"name": "Chiffre net"},
    }
    _deploy(world, {"nrv": term})
    search = CatalogSearch(world.session, GrantAuthorization(world.session))
    terms = GlossaryService(world.session, GrantAuthorization(world.session))
    shown = terms.get(world.bob, "dev", "nrv", languages=("de", "fr"))
    assert (shown.name, shown.language) == ("Net revenue", "de")
    assert search.search(world.bob, "dev", "chiffre", languages=("de", "fr")).items == []
    (definition,) = search.search(
        world.bob, "dev", "umsatz", kind=SearchKind.TERM, languages=("de", "fr")
    ).items
    assert (definition.matched, definition.language) == ("definition", "de")
    (name,) = search.search(
        world.bob, "dev", "chiffre", kind=SearchKind.TERM, languages=("fr",)
    ).items
    assert (name.matched, name.language) == ("name", "fr")
    by_name = search.search(world.bob, "dev", "chiffre", languages=("fr",)).items
    assert {(h.kind, h.matched) for h in by_name} == {
        ("term", "name"),
        ("column", "term"),
    }


def test_without_read_environment_there_are_no_terms_and_no_term_matches(world: World) -> None:
    _glossary(world)
    carol = _person(world.session, "carol")
    GrantService(world.session, AllowAllAuthorization()).grant(
        world.admin,
        principal="carol",
        action=Action.READ_TABLE,
        kind=SecurableKind.TABLE,
        environment="dev",
        namespace="silver",
        table="orders",
    )
    assert world.search(carol, "fulfilment").items == []
    assert world.search(carol, "fulfilment", kind=SearchKind.TERM).items == []
    assert [h.name for h in world.search(carol, "status").items] == ["silver.orders.status"]


def _deploy(world: World, glossary: dict[str, dict[str, object]]) -> None:
    """Write a glossary from the repository `shop`.

    Parameters
    ----------
    world
        The fixture's world.
    glossary
        The manifest's `glossary` section.
    """
    repo = Repository(id=uuid.uuid4(), name="shop", kind=RepositoryKind.LOCAL, url="/r")
    world.session.add(repo)
    world.session.flush()
    env_id = world.session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
    write_glossary(world.session, env_id, repo.id, {"version": 13, "glossary": glossary})
    world.session.commit()


def _linked(name: str, synonyms: list[str], links: dict[str, list[str]]) -> dict[str, object]:
    """Build one term of a manifest.

    Parameters
    ----------
    name
        Its name.
    synonyms
        Its main-language synonyms.
    links
        Its links in manifest form.

    Returns
    -------
    dict
        The term.
    """
    return {
        "name": name,
        "definition": "Plain.",
        "owner": "ops",
        "synonyms": synonyms,
        "links": links,
    }


def _both_scan_orders(world: World, q: str, kind: SearchKind) -> list[Page[SearchHit]]:
    """Search twice, with SQLite scanning tables forwards and then backwards.

    `reverse_unordered_selects` reverses what an unordered scan returns, so rows that tie on
    every sort key come out the other way round unless the query breaks the tie.

    Parameters
    ----------
    world
        The fixture's world.
    q
        The query.
    kind
        Only this kind.

    Returns
    -------
    list of Page[SearchHit]
        The page of each scan order.
    """
    pages = []
    for reverse in ("OFF", "ON"):
        world.session.execute(text(f"PRAGMA reverse_unordered_selects = {reverse}"))
        pages.append(world.search(world.bob, q, kind=kind))
    world.session.execute(text("PRAGMA reverse_unordered_selects = OFF"))
    return pages


def test_two_terms_at_one_rank_give_a_column_the_smaller_key_every_time(world: World) -> None:
    status = {"silver.orders": ["status"]}
    _deploy(
        world,
        {
            "zeta": _linked("Zeta", ["fulfilment"], status),
            "alpha": _linked("Alpha", ["fulfilment"], status),
            "mid": _linked("Mid", ["fulfil", "fulfilment x", "fulfilment"], status),
        },
    )
    for page in _both_scan_orders(world, "fulfilment", SearchKind.COLUMN):
        assert [(h.name, h.term, h.snippet) for h in page.items] == [
            ("silver.orders.status", "alpha", "fulfilment")
        ]
    (mid,) = world.search(world.bob, "mid", kind=SearchKind.TERM).items
    assert mid.matched == "name"
    for page in _both_scan_orders(world, "fulfil", SearchKind.TERM):
        assert [(h.name, h.matched, h.snippet) for h in page.items if h.name == "mid"] == [
            ("mid", "synonym", "fulfil")
        ]


def test_a_column_named_like_a_synonym_is_matched_by_its_name(world: World) -> None:
    _deploy(world, {"state": _linked("State", ["status"], {"silver.orders": ["status"]})})
    for page in _both_scan_orders(world, "status", SearchKind.COLUMN):
        assert [(h.name, h.matched, h.term) for h in page.items] == [
            ("silver.orders.status", "name", None)
        ]


def test_a_term_with_many_synonyms_is_one_candidate_of_the_bounded_scan(world: World) -> None:
    many = [f"other word {i}" for i in range(6)]
    _deploy(
        world,
        {
            "order_state": _linked("Order state", many, {"silver.orders": ["status"]}),
            "progress": {
                "name": "Progress",
                "definition": "Where an order stands.",
                "owner": "ops",
            },
        },
    )
    with mock.patch.object(search_module, "MAX_SCANNED", 2):
        terms = world.search(world.bob, "order", kind=SearchKind.TERM).items
        columns = world.search(world.bob, "order st", kind=SearchKind.COLUMN).items
    assert [h.name for h in terms] == ["order_state", "progress"]
    assert [(h.name, h.term) for h in columns] == [("silver.orders.status", "order_state")]
    with mock.patch.object(search_module, "MAX_SCANNED", 1):
        assert [h.name for h in world.search(world.bob, "o", kind=SearchKind.TERM).items] == [
            "order_state"
        ]


def test_rows_that_tie_on_rank_and_item_are_ordered_by_the_tie_breaks(world: World) -> None:
    """SQLite happens to keep ties in input order; Postgres does not, so the query must say it."""
    statements: list[str] = []

    def _keep(_conn: object, _cursor: object, statement: str, *args: object) -> None:
        """Keep each statement.

        Parameters
        ----------
        _conn
            The connection.
        _cursor
            The cursor.
        statement
            The SQL.
        *args
            The rest.
        """
        statements.append(statement)

    engine = world.session.get_bind()
    event.listen(engine, "before_cursor_execute", _keep)
    try:
        world.search(world.bob, "o")
    finally:
        event.remove(engine, "before_cursor_execute", _keep)
    ranked = next(s for s in statements if "ORDER BY hits.rank" in s)
    order = " ".join(ranked.rsplit("ORDER BY", 1)[1].split()).split(" LIMIT")[0]
    assert order.startswith("hits.rank, hits.kind_order, hits.sort_name, hits.sort_id, ")
    assert order.endswith("hits.by_term, hits.sort_source, hits.f7, hits.f3, hits.f4"), order


def test_a_columns_translated_label_wins_over_a_term_at_the_same_rank(world: World) -> None:
    _deploy(world, {"state": _linked("State", ["etat"], {"silver.orders": ["status"]})})
    _translate(world, "orders", "fr", "label", "Etat", subject="column", column="status")
    (column,) = [h for h in _search(world, world.bob, "etat", ("fr",)).items if h.kind == "column"]
    assert (column.name, column.matched, column.language, column.term) == (
        "silver.orders.status",
        "label",
        "fr",
        None,
    )


def test_many_terms_on_one_column_do_not_crowd_another_column_out_of_the_scan(
    world: World,
) -> None:
    """Each item is one candidate of the bounded scan, however many terms and words find it."""
    order_id = {"silver.orders": ["order_id"]}
    _deploy(
        world,
        {
            f"k{i:03d}": _linked(f"Kz {i}", [f"sal {j}" for j in range(20)], order_id)
            for i in range(250)
        },
    )

    found = world.search(world.bob, "sal", kind=SearchKind.COLUMN, limit=10)

    assert [(h.name, h.matched, h.term) for h in found.items] == [
        ("silver.orders.order_id", "term", "k000"),
        ("silver.payroll.salary", "name", None),
    ]
    assert found.next_cursor is None


def _zq(world: World, tables: dict[str, int]) -> None:
    """Create tables in `silver` whose names and columns all contain ``zq``.

    Parameters
    ----------
    world
        The fixture's world.
    tables
        Table name → how many columns it has.
    """
    for name, columns in tables.items():
        world.catalog.create_table(
            world.admin,
            TableRef("dev", _SILVER, name),
            schema=_schema(*(f"zq_{name}_{i:03}" for i in range(columns))),
        )


def _tables_only_reader(world: World, name: str, *tables: str) -> PrincipalRef:
    """Create a caller who may read the given tables of `silver` and not the environment.

    Parameters
    ----------
    world
        The fixture's world.
    name
        The caller's name.
    *tables
        The tables of `silver` it may read.

    Returns
    -------
    PrincipalRef
        The caller.
    """
    who = _person(world.session, name)
    grants = GrantService(world.session, AllowAllAuthorization())
    for table in tables:
        grants.grant(
            world.admin,
            principal=name,
            action=Action.READ_TABLE,
            kind=SecurableKind.TABLE,
            environment="dev",
            namespace="silver",
            table=table,
        )
    return who


def _counts(found: SearchKinds) -> list[int]:
    """Read the counts of the groups.

    Parameters
    ----------
    found
        The answer.

    Returns
    -------
    list of int
        The counts, in the groups' order.
    """
    return [group.count for group in found.kinds]


def test_kinds_answers_every_kind_in_order_with_its_first_hits(world: World) -> None:
    _zq(world, {"zq_a": 4, "zq_b": 3})
    _run(world, job="zq-load", started_at=datetime(2026, 11, 3, 4, 5, 6, tzinfo=UTC))
    _person(world.session, "zq-user")

    found = world.kinds(world.root, "zq", per_kind=3)

    assert [g.kind for g in found.kinds] == [
        SearchKind.TABLE,
        SearchKind.COLUMN,
        SearchKind.RUN,
        SearchKind.PRINCIPAL,
        SearchKind.TERM,
    ]
    assert _counts(found) == [2, 7, 1, 1, 0]
    assert [g.searched for g in found.kinds] == [True] * 5
    assert [g.capped for g in found.kinds] == [False] * 5
    columns = found.kinds[1]
    assert len(columns.results) == 3
    assert columns.results == world.search(world.root, "zq", kind=SearchKind.COLUMN, limit=3).items
    assert found.kinds[2].results[0].started_at == datetime(2026, 11, 3, 4, 5, 6, tzinfo=UTC)
    assert found.kinds[4].results == []


def test_a_kinds_first_hits_are_the_first_page_of_its_search(world: World) -> None:
    _zq(world, {"zq_a": 4, "zq_b": 3})

    first = world.kinds(world.root, "zq", per_kind=3).kinds[1].results
    page = world.search(world.root, "zq", kind=SearchKind.COLUMN, limit=3)
    rest = world.search(
        world.root, "zq", kind=SearchKind.COLUMN, limit=4, cursor=page.next_cursor
    ).items
    everything = world.search(world.root, "zq", kind=SearchKind.COLUMN, limit=7).items

    assert len(rest) == 4
    assert first + rest == everything


def test_a_count_stops_at_the_cap_and_says_so(world: World) -> None:
    _zq(world, {"zq_wide": 150})

    columns = world.kinds(world.root, "zq").kinds[1]

    assert (columns.count, columns.capped) == (100, True)
    assert len(columns.results) == 5


def test_a_count_of_exactly_the_cap_is_not_capped(world: World) -> None:
    _zq(world, {"zq_wide": 100})

    columns = world.kinds(world.root, "zq_wide_").kinds[1]

    assert (columns.count, columns.capped) == (100, False)


def test_a_count_counts_only_readable_hits(world: World) -> None:
    _zq(world, {"zq_a": 4, "zq_b": 3})
    carol = _environment_reader(world, "carol", "zq_a")

    found = world.kinds(carol, "zq")

    assert _counts(found)[:2] == [1, 4]
    assert [h.name for h in found.kinds[0].results] == ["silver.zq_a"]
    assert all(h.table == "zq_a" for h in found.kinds[1].results)
    assert "zq_b" not in repr(found)


def test_a_reader_without_the_environment_is_not_searched_for_runs_and_terms(
    world: World,
) -> None:
    _zq(world, {"zq_a": 4})
    _run(world, job="zq-load")
    _person(world.session, "zq-user")
    carol = _tables_only_reader(world, "carol", "zq_a")

    found = world.kinds(carol, "zq")

    assert [(g.kind, g.searched) for g in found.kinds] == [
        (SearchKind.TABLE, True),
        (SearchKind.COLUMN, True),
        (SearchKind.RUN, False),
        (SearchKind.PRINCIPAL, False),
        (SearchKind.TERM, False),
    ]
    assert _counts(found) == [1, 4, 0, 0, 0]
    assert world.kinds(world.bob, "zq").kinds[3].searched is False
    assert world.kinds(world.bob, "zq").kinds[2].searched is True


def test_a_cut_walk_caps_only_a_kind_that_had_reached_the_cap(world: World) -> None:
    _zq(world, {"zq_a": 4, "zq_b": 3})

    with (
        mock.patch.object(search_module, "MAX_SCANNED", 5),
        mock.patch.object(search_module, "COUNT_CAP", 2),
    ):
        found = world.kinds(world.root, "zq")
    with mock.patch.object(search_module, "MAX_SCANNED", 5):
        uncapped = world.kinds(world.root, "zq")

    assert [(g.count, g.capped) for g in found.kinds] == [
        (2, True),
        (2, True),
        (0, False),
        (0, False),
        (0, False),
    ]
    assert [(g.count, g.capped) for g in uncapped.kinds[:2]] == [(2, False), (3, False)]
    assert [g.searched for g in uncapped.kinds] == [True] * 5


def test_a_cut_walk_does_not_reveal_hidden_candidates(world: World) -> None:
    _zq(world, {"zq_a": 4, "zq_b": 4, "zq_c": 4, "zq_d": 4, "zq_z": 2})
    carol = _tables_only_reader(world, "carol", "zq_z")

    with mock.patch.object(search_module, "MAX_SCANNED", 5):
        found = world.kinds(carol, "zq")
    page = world.search(carol, "zq", kind=SearchKind.TABLE)

    assert [(g.count, g.capped) for g in found.kinds[:2]] == [(1, False), (0, False)]
    assert [h.name for h in found.kinds[0].results] == ["silver.zq_z"]
    assert [h.name for h in page.items] == ["silver.zq_z"]
    assert page.next_cursor is None


def test_the_walk_stops_once_every_kind_is_past_the_cap(world: World) -> None:
    _zq(world, {"zq_a": 40, "zq_b": 40, "zq_c": 40})
    carol = _tables_only_reader(world, "carol", "zq_a", "zq_b", "zq_c")
    yielded: list[object] = []
    walk = search_module._walk

    def _counting(
        session: Session,
        selects: Sequence[Select[tuple[Any, ...]]],
        may_see: Callable[[Any], bool],
        *,
        max_scanned: int | None,
        on_cut: Callable[[], None] | None = None,
    ) -> Generator[object]:
        """Walk, noting every row handed on.

        Parameters
        ----------
        session
            Database session.
        selects
            The candidate selects.
        may_see
            Whether the caller may read what a row names.
        max_scanned
            The most candidates examined.
        on_cut
            Called when the walk stops at `max_scanned`.

        Yields
        ------
        object
            Each row the walk yields.
        """
        for row in walk(session, selects, may_see, max_scanned=max_scanned, on_cut=on_cut):
            yielded.append(row)
            yield row

    with (
        mock.patch.object(search_module, "COUNT_CAP", 2),
        mock.patch.object(search_module, "_walk", _counting),
    ):
        found = world.kinds(carol, "zq")

    assert [(g.count, g.capped) for g in found.kinds[:2]] == [(2, True), (2, True)]
    # three tables, then columns until the third column passes the cap, then the stop
    assert len(yielded) == 6


@pytest.mark.parametrize("per_kind", [0, 21])
def test_per_kind_out_of_range_is_refused(world: World, per_kind: int) -> None:
    with pytest.raises(ValidationError, match="per_kind must be between 1 and 20"):
        world.kinds(world.bob, "o", per_kind=per_kind)


def test_the_text_is_refused_before_per_kind(world: World) -> None:
    with pytest.raises(ValidationError, match="between 1 and 200 characters"):
        world.kinds(world.bob, "  ", per_kind=0)
    with pytest.raises(ValidationError, match="control, format or surrogate"):
        world.kinds(world.bob, "a\x00b")


def test_an_unknown_environment_is_404_or_reads_as_one_the_caller_has_no_grant_in(
    session: Session, world: World, tmp_path: Path
) -> None:
    allow = CatalogSearch(session, AllowAllAuthorization())
    with pytest.raises(NotFoundError, match="nope"):
        allow.kinds(world.admin, "nope", "x")

    world.catalog.create_environment(world.admin, name="other", storage=_config(tmp_path / "o"))
    grants = CatalogSearch(session, GrantAuthorization(session))
    assert grants.kinds(world.alice, "nope", "x") == grants.kinds(world.alice, "other", "x")
    assert [g.searched for g in grants.kinds(world.alice, "nope", "x").kinds] == [
        True,
        True,
        False,
        False,
        False,
    ]
    with pytest.raises(NotFoundError, match="nope"):
        grants.kinds(world.root, "nope", "x")
    assert _counts(grants.kinds(world.alice, "nope", "x")) == [0] * 5


def test_a_person_search_answers_alike_for_a_missing_and_an_existing_environment(
    session: Session, world: World, tmp_path: Path
) -> None:
    clerk = _person(session, "clerk")
    GrantService(session, AllowAllAuthorization()).grant(
        world.admin, principal="clerk", action=Action.MANAGE_PRINCIPAL, kind=SecurableKind.INSTANCE
    )
    world.catalog.create_environment(world.admin, name="other", storage=_config(tmp_path / "o"))
    grants = CatalogSearch(session, GrantAuthorization(session))

    for kind in (None, SearchKind.PRINCIPAL):
        missing = grants.search(clerk, "nope", "bob", kind=kind)
        existing = grants.search(clerk, "other", "bob", kind=kind)
        assert missing == existing
        assert [(h.kind, h.principal) for h in missing.items] == [(SearchKind.PRINCIPAL, "bob")]
    assert grants.search(clerk, "nope", "bob", kind=SearchKind.TABLE).items == []
    found = grants.kinds(clerk, "nope", "bob")
    assert found == grants.kinds(clerk, "other", "bob")
    assert _counts(found) == [0, 0, 0, 1, 0]
