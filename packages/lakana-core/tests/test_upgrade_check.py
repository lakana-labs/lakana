"""The upgrade to this release stops while the database holds a form it no longer reads."""

from __future__ import annotations

import shutil
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from upgrade_check_helpers import (
    RELEASE_0_25,
    a_name_taken_meanwhile_moves_no_right,
    contents,
    names_change_and_no_right_moves,
    old_deployment,
    old_dropped_table,
    old_environment,
    old_policy,
    old_reader,
    old_right,
    old_table,
    run_script,
)

from lakana_core import migrate
from lakana_core.auth import PrincipalRef
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import (
    ColumnMask,
    Grant,
    Group,
    Namespace,
    RowFilter,
    Table,
    TableType,
)
from lakana_core.policy.field_binding import UnreadablePolicyError
from lakana_core.policy.resolver import PolicyResolver
from lakana_core.upgrade_check import (
    LISTED,
    OLD_REVISION,
    OldForm,
    OldFormKind,
    SchemaAge,
    UpgradeStoppedError,
    find_old_forms,
    stop_message,
    suggested_name,
)


@pytest.fixture(scope="module")
def _release_0_25(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Build the empty database of release 0.25.0 once.

    Parameters
    ----------
    tmp_path_factory
        Holds the file.

    Returns
    -------
    Path
        The file.
    """
    path = tmp_path_factory.mktemp("release") / "lakana.db"
    migrate.upgrade(f"sqlite:///{path}", RELEASE_0_25)
    return path


@pytest.fixture
def engine(_release_0_25: Path, tmp_path: Path) -> Iterator[sa.Engine]:
    """Give each test its own database of release 0.25.0.

    Parameters
    ----------
    _release_0_25
        The empty database.
    tmp_path
        Holds the copy.

    Yields
    ------
    Engine
        An engine on the copy.
    """
    engine = sa.create_engine(
        f"sqlite:///{shutil.copy(_release_0_25, tmp_path / 'lakana.db')}",
        poolclass=sa.pool.NullPool,
    )
    yield engine
    engine.dispose()


def _url(engine: sa.Engine) -> str:
    """Give the URL of an engine's database.

    Parameters
    ----------
    engine
        The engine.

    Returns
    -------
    str
        The URL.
    """
    return engine.url.render_as_string(hide_password=False)


def _found(engine: sa.Engine, age: SchemaAge = SchemaAge.PREVIOUS) -> list[OldForm]:
    """Run the check.

    Parameters
    ----------
    engine
        The database.
    age
        Which release's schema it has.

    Returns
    -------
    list of OldForm
        What it finds.
    """
    with engine.connect() as connection:
        return list(find_old_forms(connection, age))


@pytest.mark.parametrize("binding", ["names", "unbound", "something-new"])
@pytest.mark.parametrize("column", ["email", None], ids=["mask", "filter"])
def test_the_steps_of_a_stopped_upgrade_never_leave_a_table_unprotected(
    engine: sa.Engine, binding: str, column: str | None
) -> None:
    """Each step is done as printed; a policy is active after every one, and then it upgrades."""
    model = RowFilter if column is None else ColumnMask
    with Session(engine) as session:
        table = old_table(session, old_environment(session), ("sales",), "customers")
        policy_id = old_policy(session, table, binding, column=column).id
        session.commit()
    path = Path(engine.url.database or "")
    before, stored = path.read_bytes(), contents(engine)

    with pytest.raises(UpgradeStoppedError) as stopped:
        migrate.upgrade(_url(engine))

    message = str(stopped.value)
    assert "`sales.customers`" in message and "1 old form " in message
    assert "Release 0.25.0 runs on this database as it is." in message
    assert "secret-rule" not in message
    assert path.read_bytes() == before
    assert contents(engine) == stored

    (form,) = _found(engine)
    assert form.text() in message
    group = "row-filter" if column is None else "column-mask"
    subject = "--env prod --principal ana --expression '<its expression>'"
    named = "sales.customers" if column is None else "sales.customers email"
    assert f"lakana {group} create {subject} {named}" in form.steps[0]
    assert f"lakana {group} revoke {policy_id}" in form.steps[1]
    for step in form.steps:
        with Session(engine) as session:
            if f"{group} create" in step:
                table = session.scalars(sa.select(Table)).one()
                old_policy(session, table, "field_ids", column=column)
            if f"{group} revoke" in step:
                revoked = sa.update(model).where(model.id == policy_id)
                session.execute(revoked.values(revoked_at=sa.func.current_timestamp()))
            session.commit()
            active = sa.select(sa.func.count()).select_from(model).where(model.revoked_at.is_(None))
            assert session.scalar(active)
    migrate.upgrade(_url(engine))
    assert contents(engine)["alembic_version"] != stored["alembic_version"]


@pytest.mark.parametrize("column", ["email", None], ids=["mask", "filter"])
def test_a_policy_the_old_worker_still_binds_has_no_command(
    engine: sa.Engine, column: str | None
) -> None:
    with Session(engine) as session:
        table = old_table(session, old_environment(session), ("sales",), "customers")
        old_policy(session, table, "pending", column=column)
        session.commit()
    (form,) = _found(engine)
    assert "no command; the worker of 0.25.0" in form.text()
    assert "`lakana" not in form.text() and "revoke" not in form.text()
    with pytest.raises(UpgradeStoppedError) as stopped:
        migrate.upgrade(_url(engine))
    assert "revoke" not in str(stopped.value)


def test_a_policy_is_created_again_for_its_group(engine: sa.Engine) -> None:
    with Session(engine) as session:
        table = old_table(session, old_environment(session), ("sales",), "-orders")
        mask = old_policy(session, table, "unbound", column="e mail")
        team = Group(id=uuid.uuid4(), name="team one")
        session.add(team)
        session.flush()
        mask.principal_id, mask.group_id = None, team.id
        session.commit()
    (form,) = _found(engine)
    assert form.steps[0].endswith(
        "lakana column-mask create --env prod --group 'team one' "
        "--expression '<its expression>' sales.-orders 'e mail'"
    )


@pytest.mark.parametrize(
    ("namespace", "name", "table_type"),
    [
        (("sales",), "a%b", TableType.ICEBERG),
        (("sa.les", "eu"), "orders", TableType.ICEBERG),
        (("s..x",), "orders", TableType.ICEBERG),
        (("sales",), "a.b", TableType.VIEW),
    ],
    ids=["table", "namespace-above", "by-script", "view"],
)
def test_a_policy_has_no_command_until_its_table_is_renamed(
    engine: sa.Engine, namespace: tuple[str, ...], name: str, table_type: TableType
) -> None:
    """The new name could be another table's by then, and the old policy would go for nothing."""
    with Session(engine) as session:
        env = old_environment(session)
        old_policy(session, old_table(session, env, namespace, name, table_type), "unbound")
        for taken in ("a_b", "orders"):
            old_table(session, env, ("sales",), taken)
        session.commit()
    (form,) = [form for form in _found(engine) if form.kind is OldFormKind.POLICY]
    assert "rename its table or namespace first" in form.text()
    assert "run this check again" in form.text()
    assert not [word for word in ("lakana", "create", "revoke") if word in form.text()]


def test_each_command_proposes_a_name_that_is_free_and_its_own(engine: sa.Engine) -> None:
    """Taken by a namespace without a row, a right, a dropped table or a deployed project."""
    with Session(engine) as session:
        env = old_environment(session)
        for name in ("a%b", "a.b", "c%d", "e%f", "g%h"):
            old_table(session, env, ("s",), name)
        old_table(session, env, ("s", "c_d", "deep"), "ok")
        old_dropped_table(session, env, "s", "e_f")
        old_deployment(session, env, "shop", {"table": "s.g_h", "write": "append"})
        for part in ("x%y", "x.y", "v%w"):
            old_table(session, env, (part,), "ok")
        old_right(session, env, "bo", "v_w", "below")
        session.commit()
    commands = [form.steps[0].split() for form in _found(engine)]
    assert {words[-1]: words[words.index("--to") + 1] for words in commands} == {
        "a%b": "a_b",
        "a.b": "a_b_2",
        "c%d": "c_d_2",
        "e%f": "e_f_2",
        "g%h": "g_h_2",
        "x%y": "x_y",
        "x.y": "x_y_2",
        "v%w": "v_w_2",
    }


def test_the_script_gives_every_name_a_free_one_and_moves_no_right(engine: sa.Engine) -> None:
    names_change_and_no_right_moves(engine)


@pytest.mark.parametrize("go_on", [False, True], ids=["stops", "goes-on"])
def test_the_script_changes_nothing_when_a_new_name_is_taken_by_then(
    engine: sa.Engine, go_on: bool
) -> None:
    a_name_taken_meanwhile_moves_no_right(engine, go_on=go_on)


def test_a_policy_of_a_view_is_not_said_to_be_created_again(engine: sa.Engine) -> None:
    """The previous release creates none on a view."""
    with Session(engine) as session:
        table = old_table(session, old_environment(session), ("s",), "v", TableType.VIEW)
        old_policy(session, table, "unbound")
        session.commit()
    (form,) = _found(engine)
    assert "create --" not in form.text()
    assert "revoke" not in form.steps[0]


def test_a_policy_that_came_back_later_names_the_release_that_runs(engine: sa.Engine) -> None:
    """After this release's migration 0.25.0 cannot run on the database, nor bind a policy."""
    migrate.upgrade(_url(engine))
    with Session(engine) as session:
        table = old_table(session, old_environment(session), ("sales",), "a%b")
        old_policy(session, table, "pending")
        session.commit()
    (form,) = found = _found(engine, SchemaAge.LATER)
    assert "create" in form.steps[0] and "revoke" in form.steps[1]
    message = stop_message(found, SchemaAge.LATER)
    assert message is not None
    assert "0.25.0" not in message and "The release that ran before runs" in message


@pytest.mark.parametrize(
    ("revision", "age"),
    [
        (None, SchemaAge.OLDER),
        ("f8b2c4d6e0a1", SchemaAge.OLDER),
        (OLD_REVISION, SchemaAge.PREVIOUS),
        ("7e1c4b9d2a58", SchemaAge.LATER),
        ("of-a-later-release", SchemaAge.LATER),
    ],
)
def test_a_database_is_as_old_as_its_migration(revision: str | None, age: SchemaAge) -> None:
    assert OLD_REVISION == RELEASE_0_25
    assert migrate.schema_age(revision) is age


@pytest.mark.parametrize("binding", ["names", "pending", "unbound", "something-new"])
@pytest.mark.parametrize("column", ["email", None], ids=["mask", "filter"])
def test_nothing_masked_becomes_readable_by_the_upgrade(
    engine: sa.Engine, binding: str, column: str | None
) -> None:
    """Even a database upgraded around the check refuses the read; it never leaves a policy out."""
    from pyiceberg.types import LongType, NestedField, StringType

    from lakana_core.policy.field_binding import PolicySchema

    with Session(engine) as session:
        table = old_table(session, old_environment(session), ("sales",), "customers")
        old_policy(session, table, binding, column=column)
        reader = old_reader(session)
        ana = PrincipalRef(id=reader.id, name=reader.name, type=reader.type)
        session.commit()
        table_id = table.id
    migrate.upgrade(_url(engine), "7e1c4b9d2a58")  # a named revision is not checked
    schema = PolicySchema.of(
        [
            NestedField(1, "id", LongType(), required=False),
            NestedField(2, "email", StringType(), required=False),
            NestedField(3, "region", StringType(), required=False),
        ]
    )
    ref = TableRef("prod", NamespacePath(("sales",)), "customers")
    with Session(engine) as session, pytest.raises(UnreadablePolicyError):
        PolicyResolver(session).resolve(ana, ref, table_id=table_id, schema=schema)


@pytest.mark.parametrize(
    "table_type", [TableType.EXTERNAL, TableType.VIEW, TableType.ARTIFACT], ids=str
)
def test_a_policy_of_a_table_without_field_ids_stops_nothing(
    engine: sa.Engine, table_type: TableType
) -> None:
    with Session(engine) as session:
        table = old_table(session, old_environment(session), ("sales",), "raw", table_type)
        old_policy(session, table, "names")
        session.commit()
    migrate.upgrade(_url(engine))


@pytest.mark.parametrize(
    ("namespace", "name", "kind", "command"),
    [
        (("s",), "a.b", OldFormKind.TABLE, "table rename --parts --to a_b --env prod s a.b"),
        (("s",), "100%", OldFormKind.TABLE, "table rename --parts --to 100_ --env prod s 100%"),
        (("s",), "a+b", OldFormKind.TABLE, "table rename --parts --to a_b --env prod s a+b"),
        (("s",), "a+.b", OldFormKind.TABLE, "table rename --parts --to a_b --env prod s a+.b"),
        (("s",), " a", OldFormKind.TABLE, "table rename --parts --to a --env prod s ' a'"),
        (("s",), "-a.b", OldFormKind.TABLE, "table rename --parts --to -a_b --env prod -- s -a.b"),
        (
            ("s",),
            "it's",
            OldFormKind.TABLE,
            """table rename --parts --to it_s --env prod s 'it'"'"'s'""",
        ),
        (
            ("s", "le.gacy"),
            "t",
            OldFormKind.NAMESPACE,
            "ns rename --parts --to le_gacy --env prod s le.gacy",
        ),
    ],
)
def test_a_name_no_new_table_may_have_stops_the_upgrade_with_the_rename(
    engine: sa.Engine, namespace: tuple[str, ...], name: str, kind: OldFormKind, command: str
) -> None:
    """Every command here was run with release 0.25.0."""
    with Session(engine) as session:
        old_table(session, old_environment(session), namespace, name)
        session.commit()
    (form,) = _found(engine)
    assert (form.kind, form.steps) == (kind, (f"lakana {command}",))
    with pytest.raises(UpgradeStoppedError):
        migrate.upgrade(_url(engine))


def test_a_hidden_character_is_seen_and_reaches_the_command_as_it_is(engine: sa.Engine) -> None:
    with Session(engine) as session:
        old_table(session, old_environment(session), ("s",), "or\u200bders")
        session.commit()
    (form,) = _found(engine)
    assert "\u200b" not in form.text()
    words = subprocess.run(
        ["bash", "-c", f"printf '%s\\n' {form.steps[0]}"],
        capture_output=True,
        check=True,
        env={"LC_ALL": "C.UTF-8"},
    ).stdout.decode()
    assert words.splitlines()[-1] == "or\u200bders"


def test_the_commands_are_listed_in_an_order_in_which_each_still_finds_its_name(
    engine: sa.Engine,
) -> None:
    with Session(engine) as session:
        env = old_environment(session)
        old_table(session, env, ("a.b",), "t.1")
        old_table(session, env, ("a.b", "c.d"), "ok")
        session.commit()
    assert [form.steps[0].split(" --env prod ")[1] for form in _found(engine)] == [
        "a.b t.1",
        "a.b c.d",
        "a.b",
    ]


@pytest.mark.parametrize("name", ["a..b", ".a", "a.", "a. .b"])
@pytest.mark.parametrize("table_type", [TableType.ICEBERG, TableType.ARTIFACT], ids=str)
def test_a_name_with_an_empty_part_is_changed_in_the_database(
    engine: sa.Engine, name: str, table_type: TableType
) -> None:
    """The printed statements are all it takes: the policy shows the new name, and it upgrades."""
    with Session(engine) as session:
        table = old_table(session, old_environment(session), ("s",), name, table_type)
        old_policy(session, table, "field_ids")
        session.commit()
    (form,) = _found(engine)
    assert form.kind is OldFormKind.UNREACHABLE
    assert run_script(engine, form)
    with Session(engine) as session:
        renamed = session.scalars(sa.select(Table.name)).one()
        assert "." not in renamed
        assert session.scalars(sa.select(ColumnMask.table)).one() == renamed
    migrate.upgrade(_url(engine))


def test_a_namespace_with_an_empty_part_moves_with_all_that_names_it(engine: sa.Engine) -> None:
    """Its children, a namespace grant and a policy follow; another namespace does not."""
    with Session(engine) as session:
        env = old_environment(session)
        old_table(session, env, ("s", "a..'\u200bb"), "ok")
        below = old_table(session, env, ("s", "a..'\u200bb", "k.d"), "t.1")
        mask = old_policy(session, below, "field_ids")
        mask.environment_id, mask.namespace = env.id, "s\x1fa..'\u200bb\x1fk.d"
        old_table(session, env, ("s", "a-'\u200bbc"), "ok")
        old_right(session, env, "bo", "s", "a..'\u200bb")
        session.commit()
    first, table, child, *_ = _found(engine)
    assert first.kind is OldFormKind.UNREACHABLE and "\u200b" not in first.text()
    assert table.steps[0].endswith("--env prod s a_b k.d t.1")
    assert child.steps[0].endswith("--env prod s a_b k.d")
    assert run_script(engine, first)
    with Session(engine) as session:
        assert set(session.scalars(sa.select(Namespace.path))) == {
            "s\x1fa_b",
            "s\x1fa_b\x1fk.d",
            "s\x1fa-'\u200bbc",
        }
        assert session.scalars(sa.select(Grant.namespace)).one() == "s\x1fa_b"
        assert session.scalars(sa.select(ColumnMask.namespace)).one() == "s\x1fa_b\x1fk.d"


def test_an_artifact_is_stored_again_before_the_old_one_is_dropped(engine: sa.Engine) -> None:
    """0.25.0 drops one with a dot by a request alone; one below an old name waits."""
    with Session(engine) as session:
        env = old_environment(session)
        for name in ("top 5%", "churn ", "-m\u200b", "v 1.2%"):
            old_table(session, env, ("m",), name, TableType.ARTIFACT)
        old_table(session, env, ("n.o",), "x.1", TableType.ARTIFACT)
        old_table(session, env, ("n", "o"), "x.1", TableType.ARTIFACT)
        session.commit()
    forms = [form for form in _found(engine) if form.kind is OldFormKind.ARTIFACT]
    assert all("drop" not in form.steps[0] and "DELETE" not in form.steps[0] for form in forms)
    (waits,) = [form for form in forms if len(form.steps) == 1]
    assert "`n.o` > `x.1`: its namespace is renamed first" in waits.text()
    drops = "\n".join(form.steps[1] for form in forms if form is not waits)
    assert "5%" not in drops
    assert "lakana artifact drop --env prod 'm.churn '" in drops
    assert "lakana artifact drop --env prod $'m.-m\\U0000200b'" in drops
    assert '"$LAKANA_URL/api/v1/environments/prod/namespaces/m/artifacts/v%201.2%25"' in drops
    assert '"$LAKANA_URL/api/v1/environments/prod/namespaces/n.o/artifacts/x.1"' in drops


def test_a_deleted_environment_counts_while_it_can_be_restored(engine: sa.Engine) -> None:
    with Session(engine) as session:
        old_dropped_table(session, old_environment(session, "old", deleted=True), "s", "a%b")
        old_dropped_table(session, old_environment(session, "fine", deleted=True), "s", "ab")
        gone = old_environment(session, "gone", deleted=True)
        gone.purge_after = gone.deleted_at
        old_dropped_table(session, gone, "s", "a%b")
        # In a live environment a dropped table comes back under a new name (`undrop --as`).
        old_dropped_table(session, old_environment(session), "s", "a%b")
        session.commit()
    assert [(form.kind, form.steps) for form in _found(engine)] == [
        (OldFormKind.DELETED_ENVIRONMENT, ("lakana env restore old",))
    ]


def test_a_current_deployment_that_does_not_say_how_a_table_is_written_stops_the_upgrade(
    engine: sa.Engine,
) -> None:
    with Session(engine) as session:
        env = old_environment(session)
        old_deployment(session, env, "old", {"table": "s.a", "materialize": "incremental"})
        old_deployment(
            session, env, "new", {"table": "s.b", "materialize": "incremental", "write": "append"}
        )
        session.commit()
    (form,) = _found(engine)
    assert (form.kind, form.steps) == (OldFormKind.PROJECT, ("lakana deploy --env prod old",))
    with pytest.raises(UpgradeStoppedError, match="`lakana undeploy REPO --env ENV`"):
        migrate.upgrade(_url(engine))


def test_the_message_names_the_first_of_many_and_says_where_all_are(engine: sa.Engine) -> None:
    with Session(engine) as session:
        env = old_environment(session)
        for number in range(LISTED + 5):
            old_table(session, env, ("s",), f"t.{number:02d}")
        session.commit()
    with pytest.raises(UpgradeStoppedError) as stopped:
        migrate.upgrade(_url(engine))
    message = str(stopped.value)
    assert f"{LISTED + 5} old forms" in message
    assert message.count("lakana table rename") == LISTED
    assert "- and 5 more" in message
    assert "`lakana-server check-upgrade` of this release lists every one." in message


def test_a_database_from_before_the_binding_is_not_judged_but_stopped(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'old.db'}"
    migrate.upgrade(url, "f8b2c4d6e0a1")  # 0066, which added the binding
    engine = sa.create_engine(url, poolclass=sa.pool.NullPool)
    with engine.begin() as connection:
        connection.execute(sa.text("ALTER TABLE column_masks DROP COLUMN binding"))
        connection.execute(sa.text("PRAGMA foreign_keys=OFF"))
        connection.execute(
            sa.text(
                "INSERT INTO column_masks (id, principal_id, environment, namespace, 'table',"
                " 'column', expression, created_by, created_at) VALUES ('1', '2', 'dev', 's',"
                " 't', 'c', 'x', '2', '2026-11-05 00:00:00')"
            )
        )
    with pytest.raises(UpgradeStoppedError, match=r"upgrade to 0\.25\.0 first") as stopped:
        migrate.upgrade(url)
    assert "runs on this database as it is" not in str(stopped.value)


def test_an_empty_database_upgrades(engine: sa.Engine) -> None:
    migrate.upgrade(_url(engine))


@pytest.mark.parametrize(
    ("name", "suggested"),
    [
        ("a.b%c", "a_b_c"),
        ("a..b", "a_b"),
        (" x\u200b", "x_"),
        ("cafe\u0301", "café"),
        ("  ", "NEW_NAME"),
    ],
)
def test_the_suggested_name_is_one_the_rules_accept(name: str, suggested: str) -> None:
    assert suggested_name(name) == suggested
