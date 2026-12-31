"""A database of release 0.25.0 that holds old forms, for the tests of the upgrade check."""

from __future__ import annotations

import uuid
from datetime import timedelta

import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from lakana_core.auth import Action, PrincipalRef, Securable, SecurableKind
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.identifiers import NAMESPACE_SEPARATOR, NamespacePath
from lakana_core.models import (
    Base,
    ColumnMask,
    Environment,
    EnvironmentDeployment,
    Grant,
    JobVersion,
    Namespace,
    Principal,
    PrincipalType,
    Repository,
    RepositoryKind,
    RowFilter,
    Table,
    TableLocation,
    TableLocationState,
    TableType,
)
from lakana_core.models.base import utcnow
from lakana_core.upgrade_check import (
    OldForm,
    OldFormKind,
    SchemaAge,
    find_old_forms,
    stop_message,
)

RELEASE_0_25 = "5b8e2f1a9c63"
"""The migration release 0.25.0 ends with."""


def old_environment(session: Session, name: str = "prod", *, deleted: bool = False) -> Environment:
    """Add an environment.

    Parameters
    ----------
    session
        The session.
    name
        Its name.
    deleted
        It is deleted and can still be restored.

    Returns
    -------
    Environment
        The environment.
    """
    env = Environment(id=uuid.uuid4(), name=name, storage_root=f"file:///{name}")
    if deleted:
        env.deleted_at, env.purge_after = utcnow(), utcnow() + timedelta(days=1)
    session.add(env)
    session.flush()
    return env


def old_table(
    session: Session,
    env: Environment,
    namespace: tuple[str, ...],
    name: str,
    table_type: TableType = TableType.ICEBERG,
) -> Table:
    """Add a table with any name, as an earlier release stored it.

    Parameters
    ----------
    session
        The session.
    env
        Its environment.
    namespace
        The parts of its namespace; the row is added when it is not there.
    name
        Its name.
    table_type
        Its type.

    Returns
    -------
    Table
        The table; not in the session.
    """
    path = NAMESPACE_SEPARATOR.join(namespace)
    row = session.scalar(
        sa.select(Namespace).where(Namespace.environment_id == env.id, Namespace.path == path)
    )
    if row is None:
        row = Namespace(id=uuid.uuid4(), environment_id=env.id, path=path)
        session.add(row)
        session.flush()
    values = {
        "id": uuid.uuid4(),
        "namespace_id": row.id,
        "name": name,
        "table_type": table_type,
    }
    # Not through the session, which would also name the columns that were added since.
    session.execute(sa.insert(Table).values(values))
    return Table(**values)


def old_reader(session: Session, name: str = "ana") -> Principal:
    """Add a person, or give the one of this name.

    Parameters
    ----------
    session
        The session.
    name
        The name.

    Returns
    -------
    Principal
        The person.
    """
    found = session.scalar(sa.select(Principal).where(Principal.name == name))
    if found is not None:
        return found
    person = Principal(id=uuid.uuid4(), name=name, type=PrincipalType.USER)
    session.add(person)
    session.flush()
    return person


def old_policy(
    session: Session, table: Table, binding: str, *, column: str | None = "email"
) -> RowFilter | ColumnMask:
    """Add a column mask, or a row filter, in any binding state.

    Parameters
    ----------
    session
        The session.
    table
        Its table.
    binding
        The state.
    column
        The masked column; `None` for a row filter.

    Returns
    -------
    RowFilter or ColumnMask
        The policy; its expression holds the word ``secret-rule``.
    """
    person = old_reader(session)
    common = {
        "id": uuid.uuid4(),
        "principal_id": person.id,
        "environment": "prod",
        "namespace": "sales",
        "table": table.name,
        "table_id": table.id,
        "created_by": person.id,
        "created_at": utcnow(),
        "binding": binding,
    }
    policy: RowFilter | ColumnMask = (
        RowFilter(expression="region = 'secret-rule'", field_ids={"region": 3}, **common)
        if column is None
        else ColumnMask(
            column=column,
            expression="'secret-rule'",
            field_ids={},
            column_field_id=2,
            **common,
        )
    )
    session.add(policy)
    session.flush()
    return policy


def old_deployment(
    session: Session, env: Environment, repository: str, entry: dict[str, object]
) -> None:
    """Deploy a project whose manifest has one asset.

    Parameters
    ----------
    session
        The session.
    env
        The environment.
    repository
        The project's name.
    entry
        The asset's manifest entry.
    """
    repo = Repository(
        id=uuid.uuid4(), name=repository, kind=RepositoryKind.LOCAL, url=f"/{repository}"
    )
    session.add(repo)
    session.flush()
    version = JobVersion(
        id=uuid.uuid4(),
        repository_id=repo.id,
        environment_id=env.id,
        commit_sha="a" * 40,
        manifest_json={"version": 3, "assets": [entry]},
        code_uri="x",
        code_sha256="b" * 64,
    )
    session.add(version)
    session.flush()
    session.add(
        EnvironmentDeployment(
            environment_id=env.id, repository_id=repo.id, current_job_version_id=version.id
        )
    )
    session.flush()


def old_dropped_table(
    session: Session, env: Environment, namespace: str | tuple[str, ...], name: str
) -> None:
    """Add the record of a dropped table.

    Parameters
    ----------
    session
        The session.
    env
        Its environment.
    namespace
        Its namespace, one part or several.
    name
        Its name.
    """
    parts = [namespace] if isinstance(namespace, str) else list(namespace)
    session.add(
        TableLocation(
            id=uuid.uuid4(),
            environment_id=env.id,
            location=f"file:///{uuid.uuid4()}",
            state=TableLocationState.DROPPED,
            claimed_at=utcnow(),
            dropped_table={"namespace": parts, "row": {"name": name}},
        )
    )
    session.flush()


def old_right(session: Session, env: Environment, person: str, *namespace: str) -> None:
    """Let a person read a namespace.

    Parameters
    ----------
    session
        The session.
    env
        Its environment.
    person
        Who; added when missing.
    *namespace
        The parts of its path, which needs no row.
    """
    reader = old_reader(session, person)
    session.add(
        Grant(
            id=uuid.uuid4(),
            principal_id=reader.id,
            role=Role.VIEWER,
            kind=SecurableKind.NAMESPACE,
            environment=env.name,
            environment_id=env.id,
            namespace=NAMESPACE_SEPARATOR.join(namespace),
            granted_by=reader.id,
            granted_at=utcnow(),
        )
    )
    session.flush()


def neighbours(session: Session) -> Environment:
    """Add names no command of 0.25.0 reaches, beside what has the simplest new name already.

    Parameters
    ----------
    session
        The session.

    Returns
    -------
    Environment
        Their environment, with a different reader for each side.
    """
    env = old_environment(session)
    old_table(session, env, ("fin..pay",), "salaries")
    old_right(session, env, "ana", "fin..pay")
    old_table(session, env, ("fin_pay",), "plans")
    old_right(session, env, "bo", "fin_pay")
    # Neither the parent of an old name nor that of the simplest new one needs a row.
    old_table(session, env, ("hr..pay", "team"), "salaries")
    old_right(session, env, "ana", "hr..pay")
    old_table(session, env, ("hr_pay", "secret"), "plans")
    old_right(session, env, "bo", "hr_pay")
    # Two old names with one simplest new name.
    old_table(session, env, ("a..b",), "one")
    old_right(session, env, "ana", "a..b")
    old_table(session, env, ("a...b",), "two")
    old_right(session, env, "bo", "a...b")
    # A right on a place that holds nothing, a dropped table, and tables.
    old_table(session, env, ("law..x",), "cases")
    old_right(session, env, "bo", "law_x")
    old_table(session, env, ("ops..x",), "logs")
    old_dropped_table(session, env, ("ops..x",), "gone")
    old_dropped_table(session, env, ("ops_x",), "other")
    old_policy(session, old_table(session, env, ("s",), "t..1"), "field_ids")
    old_table(session, env, ("s",), "t_1")
    old_table(session, env, ("s",), "t...1", TableType.ARTIFACT)
    return env


def readers(engine: sa.Engine) -> dict[tuple[str, uuid.UUID], bool]:
    """Ask the real authorization who may read which table.

    Parameters
    ----------
    engine
        The database.

    Returns
    -------
    dict
        Each person and table to whether they may read it, under the table's name of now.
    """
    with Session(engine) as session:
        rows = session.execute(
            sa.select(Table.id, Table.name, Namespace.path, Environment.name.label("environment"))
            .join(Namespace, Namespace.id == Table.namespace_id)
            .join(Environment, Environment.id == Namespace.environment_id)
        ).all()
        people = session.scalars(sa.select(Principal)).all()
        return {
            (person.name, row.id): GrantAuthorization(session).permits(
                PrincipalRef(id=person.id, name=person.name, type=person.type),
                Action.READ_TABLE,
                Securable.table_scope(
                    row.environment,
                    NamespacePath.parse(row.path),
                    row.name,
                ),
            )
            for person in people
            for row in rows
        }


def run_script(engine: sa.Engine, form: OldForm, *, go_on: bool = False) -> bool:
    """Run a printed script like a database shell, one statement after the other.

    Parameters
    ----------
    engine
        The database.
    form
        The entry that holds the script.
    go_on
        Go on after an error, as a shell does that was not told to stop.

    Returns
    -------
    bool
        Whether every statement worked.
    """
    assert (form.steps[0], form.steps[-1]) == ("BEGIN;", "COMMIT;")
    worked = True
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        for statement in form.steps:
            if statement.startswith("--"):
                continue
            try:
                connection.exec_driver_sql(statement)
            except DBAPIError as error:
                # A taken name is refused as a missing one; what follows in Postgres is ignored.
                assert not worked or "null" in str(error.orig).lower()
                worked = False
                if not go_on:
                    connection.exec_driver_sql("ROLLBACK;")
                    break
    return worked


def names_change_and_no_right_moves(engine: sa.Engine) -> None:
    """Follow the printed script beside `neighbours`, and check who may read what.

    Parameters
    ----------
    engine
        A database of release 0.25.0, empty.
    """
    with Session(engine) as session:
        neighbours(session)
        session.commit()
    before = readers(engine)
    assert set(before.values()) == {True, False}
    form = script_of(engine)
    assert form.count == 8 and "8 old forms" in str(stop_message([form], SchemaAge.PREVIOUS))

    assert run_script(engine, form)

    assert readers(engine) == before
    with Session(engine) as session:
        paths = session.scalars(sa.select(Namespace.path)).all()
        names = session.scalars(sa.select(Table.name)).all()
        dropped = session.scalars(sa.select(TableLocation.dropped_table)).all()
        assert session.scalars(sa.select(ColumnMask.table)).one() == "t_1_2"
    assert not [name for name in (*paths, *names) if "." in name]
    assert {"fin_pay", "fin_pay_2", "hr_pay_2\x1fteam", "a_b", "a_b_2", "law_x_2"} <= set(paths)
    assert {"t_1", "t_1_2", "t_1_3"} <= set(names)
    assert sorted(kept["namespace"] for kept in dropped if kept) == [["ops_x"], ["ops_x_2"]]
    with engine.connect() as connection:
        assert not list(find_old_forms(connection, SchemaAge.PREVIOUS))


def a_name_taken_meanwhile_moves_no_right(engine: sa.Engine, *, go_on: bool) -> None:
    """Take the new name after the script was printed, and run it then.

    Parameters
    ----------
    engine
        A database of release 0.25.0, empty.
    go_on
        Go on after an error.
    """
    with Session(engine) as session:
        env = old_environment(session)
        old_table(session, env, ("fin..pay",), "salaries")
        old_right(session, env, "ana", "fin..pay")
        old_dropped_table(session, env, ("fin..pay",), "gone")
        old_policy(session, old_table(session, env, ("s",), "t..1"), "field_ids")
        session.commit()
        env_id = env.id
    form = script_of(engine)
    with Session(engine) as session:
        env = session.get_one(Environment, env_id)
        old_table(session, env, ("fin_pay", "secret"), "plans")
        old_right(session, env, "bo", "fin_pay")
        old_table(session, env, ("s",), "t_1")
        session.commit()
    before, rows = readers(engine), contents(engine)

    assert not run_script(engine, form, go_on=go_on)

    assert readers(engine) == before
    assert contents(engine) == rows


def script_of(engine: sa.Engine) -> OldForm:
    """Give the script that the check prints.

    Parameters
    ----------
    engine
        The database.

    Returns
    -------
    OldForm
        The entry that holds it.
    """
    with engine.connect() as connection:
        found = list(find_old_forms(connection, SchemaAge.PREVIOUS))
    (form,) = [form for form in found if form.kind is OldFormKind.UNREACHABLE]
    return form


TABLES_SINCE = {"cli_wrong_codes", "usage_storage", "usage_work"}
"""The tables that migrations after `OLD_REVISION` add, which an old database does not have."""


def contents(engine: sa.Engine) -> dict[str, object]:
    """Read the whole database: every table's columns and rows, the migration's number included.

    Parameters
    ----------
    engine
        The database.

    Returns
    -------
    dict
        Each table to its columns and its rows, sorted.
    """
    with engine.connect() as connection:
        inspector = sa.inspect(connection)
        found: dict[str, object] = {}
        for table in sorted(inspector.get_table_names()):
            columns = [(c["name"], str(c["type"])) for c in inspector.get_columns(table)]
            rows = connection.execute(sa.text(f'SELECT * FROM "{table}"')).all()  # nosec B608
            found[table] = (columns, sorted(map(repr, rows)))
    assert set(Base.metadata.tables) - TABLES_SINCE <= set(found)
    return found
