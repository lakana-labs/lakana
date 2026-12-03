"""Where a table is defined, and the strict content gate in front of the file's text.

`table_definition` gives the location to a reader of the table; `table_definition_file` gives
the text only to a reader of the environment who may read every table the file uses, without a
raw read, a view the file reads or a row filter or column mask on any of them, and writes one
`SOURCE_VIEWED` audit row per window when it does.
"""

from __future__ import annotations

import contextlib
import dataclasses
import sys
import uuid
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from core_test_helpers import deploy_assets, deploy_files, ensure_table
from sqlalchemy import delete, event, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from lakana_core.audit.service import AuditService
from lakana_core.audit.views import sessions_like
from lakana_core.auth import Action, AllowAllAuthorization, PrincipalRef, SecurableKind
from lakana_core.catalog.identity import resolve_environment_id
from lakana_core.errors import (
    AuditUnavailableError,
    NotFoundError,
    PermissionDenied,
    ValidationError,
)
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.grants.roles import Role
from lakana_core.grants.service import GrantService
from lakana_core.identifiers import NAMESPACE_SEPARATOR, NamespacePath, TableRef
from lakana_core.models import (
    AuditEvent,
    AuditEventType,
    ColumnMask,
    EnvironmentDeployment,
    JobVersion,
    Principal,
    PrincipalType,
    ProjectFile,
    ProjectFileText,
    RepositoryKind,
    RowFilter,
    Table,
    TableType,
)
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import HIDDEN, ScanRecord
from lakana_core.projects.credential_texts import store_spans, version_spans, version_texts
from lakana_core.projects.definition import (
    NOT_DEFINED,
    NOT_RECORDED_MESSAGE,
    NOT_SCANNED_MESSAGE,
    RESTRICTED_MESSAGE,
    SCAN_INCOMPLETE_MESSAGE,
    TOO_LARGE_MESSAGE,
    DefiningFile,
    DefinitionReason,
    TableDefinitionFile,
    defining_file,
    defining_ref,
    defining_scan,
    definition_for,
    deployed_definitions,
    deployed_entries,
    owned_by_git,
    table_definition,
    table_definition_file,
)
from lakana_core.projects.deploys import DeployService, JobVersionView
from lakana_core.projects.source_map import (
    GATE_VERSION,
    SOURCE_FILE_MAX_BYTES,
    ProjectFileRecord,
    text_digest,
)

F_REF = TableRef.from_dotted("dev", "gold.f")
REC = ProjectFileRecord(
    path="assets/gold/f.sql",
    table="gold.f",
    text="SELECT a FROM silver.a\n",
    normalized_sql="SELECT a FROM silver.a",
    gate_tables=("gold.f", "silver.a"),
    gate_raw=False,
)


def _rec(
    table: str = "gold.f", *gate: str, raw: bool = False, body: str | None = None
) -> ProjectFileRecord:
    """Build a record of `table` whose gate set is the table and `gate`.

    Parameters
    ----------
    table
        The dotted table the file defines.
    *gate
        The other table names the file uses.
    raw
        The record's `gate_raw`.
    body
        The file's text; `REC.text` unless given.

    Returns
    -------
    ProjectFileRecord
        The record, at `assets/<namespace>/<name>.sql`.
    """
    return ProjectFileRecord(
        path=f"assets/{table.replace('.', '/')}.sql",
        table=table,
        text=REC.text if body is None else body,
        normalized_sql=f"SELECT 1 -- {table}",
        gate_tables=tuple(sorted({table, *gate})),
        gate_raw=raw,
    )


def _tables(session: Session, *dotted: str) -> dict[str, uuid.UUID]:
    """Make the tables, in `dev`.

    Parameters
    ----------
    session
        Database session.
    *dotted
        The dotted names.

    Returns
    -------
    dict
        Dotted name to table id.
    """
    ids: dict[str, uuid.UUID] = {}
    for name in dotted:
        ref = TableRef.from_dotted("dev", name)
        ids[name] = ensure_table(session, "dev", ref.namespace.joined(), ref.name)[1]
    return ids


def _world(
    session: Session,
    *records: ProjectFileRecord,
    kind: RepositoryKind = RepositoryKind.HTTPS,
    url: str = "https://github.com/acme/analytics.git",
    gate_version: int | None = None,
) -> None:
    """Make `gold.f` and `silver.a` and deploy `records` (`REC` when none) from `analytics`.

    Parameters
    ----------
    session
        Database session.
    *records
        The deployed files.
    kind
        The repository's kind.
    url
        The repository's URL.
    gate_version
        Given, the rows' `gate_version` (`deploy_files`).
    """
    _tables(session, "gold.f", "silver.a")
    deploy_files(
        session,
        "dev",
        "analytics",
        list(records) or [REC],
        kind=kind,
        url=url,
        gate_version=gate_version,
    )


def _person(
    session: Session, name: str, *tables: str, environment: bool = False, viewer: bool = False
) -> PrincipalRef:
    """Persist a user with some grants in `dev`.

    Parameters
    ----------
    session
        Database session; commits.
    name
        The user's name.
    *tables
        Dotted tables the user gets READ_TABLE on.
    environment
        Grant READ_ENVIRONMENT on `dev`.
    viewer
        Grant the VIEWER role on `dev` (every read in it).

    Returns
    -------
    PrincipalRef
        The user.
    """
    ref = PrincipalRef(id=uuid.uuid4(), name=name, type=PrincipalType.USER)
    session.add(Principal(id=ref.id, type=ref.type, name=ref.name, is_active=True))
    session.commit()
    grants = GrantService(session, AllowAllAuthorization())
    if viewer:
        grants.grant(
            ref, principal=name, role=Role.VIEWER, kind=SecurableKind.ENVIRONMENT, environment="dev"
        )
    if environment:
        grants.grant(
            ref,
            principal=name,
            action=Action.READ_ENVIRONMENT,
            kind=SecurableKind.ENVIRONMENT,
            environment="dev",
        )
    for dotted in tables:
        table = TableRef.from_dotted("dev", dotted)
        grants.grant(
            ref,
            principal=name,
            action=Action.READ_TABLE,
            kind=SecurableKind.TABLE,
            environment="dev",
            namespace=table.namespace.joined(),
            table=table.name,
        )
    return ref


def _analyst(session: Session, name: str = "analyst") -> PrincipalRef:
    """Persist a viewer of `dev`.

    Parameters
    ----------
    session
        Database session.
    name
        The user's name.

    Returns
    -------
    PrincipalRef
        The user.
    """
    return _person(session, name, viewer=True)


def _policy(
    session: Session, kind: str, subject: PrincipalRef, dotted: str, binding: str = "pending"
) -> None:
    """Store a row filter or column mask of `subject` on a table.

    Parameters
    ----------
    session
        Database session; commits.
    kind
        ``mask`` or ``filter``.
    subject
        The principal it applies to.
    dotted
        The table.
    binding
        The binding state stored.
    """
    table = TableRef.from_dotted("dev", dotted)
    env_id, table_id = ensure_table(session, "dev", table.namespace.joined(), table.name)
    common = {
        "id": uuid.uuid4(),
        "principal_id": subject.id,
        "environment": "dev",
        "namespace": table.namespace.joined(),
        "table": table.name,
        "environment_id": env_id,
        "table_id": table_id,
        "created_by": subject.id,
        "created_at": datetime.now(UTC),
        "binding": binding,
    }
    if kind == "mask":
        session.add(ColumnMask(column="a", expression="'***'", **common))
    else:
        session.add(RowFilter(expression="a = 1", **common))
    session.commit()


def _retype(session: Session, dotted: str, table_type: TableType) -> None:
    """Change a table's type, as a replace by a view would.

    Parameters
    ----------
    session
        Database session; commits.
    dotted
        The table.
    table_type
        Its new type.
    """
    session.execute(
        update(Table)
        .where(Table.id == _tables(session, dotted)[dotted])
        .values(table_type=table_type)
    )
    session.commit()


def _file(
    session: Session, p: PrincipalRef, dotted: str = "gold.f", *, window_minutes: int = 60
) -> TableDefinitionFile:
    """Ask for the file that defines a table of `dev`.

    Parameters
    ----------
    session
        Database session.
    p
        The reader.
    dotted
        The table.
    window_minutes
        The audit window.

    Returns
    -------
    TableDefinitionFile
        The answer.
    """
    return table_definition_file(
        session,
        GrantAuthorization(session),
        p,
        TableRef.from_dotted("dev", dotted),
        session_factory=sessions_like(session),
        window_minutes=window_minutes,
    )


def _hidden(got: TableDefinitionFile) -> bool:
    """Tell whether an answer is the `restricted` refusal.

    Parameters
    ----------
    got
        The answer.

    Returns
    -------
    bool
        Whether it holds no content and the `restricted` reason and message.
    """
    return (got.content, got.bytes, got.reason, got.message) == (
        None,
        None,
        DefinitionReason.RESTRICTED,
        RESTRICTED_MESSAGE,
    )


def _without_definition(got: TableDefinitionFile) -> tuple[object, ...]:
    """Give an answer without its location.

    Parameters
    ----------
    got
        The answer.

    Returns
    -------
    tuple
        `content`, `bytes`, `reason` and `message`.
    """
    return (got.content, got.bytes, got.reason, got.message)


def _source_viewed(session: Session) -> list[AuditEvent]:
    """Read the `SOURCE_VIEWED` rows, oldest first.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    list of AuditEvent
        The rows.
    """
    session.expire_all()
    return list(
        session.scalars(
            select(AuditEvent)
            .where(AuditEvent.event_type == AuditEventType.SOURCE_VIEWED)
            .order_by(AuditEvent.occurred_at)
        )
    )


def _statements_of(session: Session, call: Callable[[], object]) -> list[str]:
    """Run `call` and return the source-map and version statements it sent.

    Parameters
    ----------
    session
        The session whose engine is watched.
    call
        What to run.

    Returns
    -------
    list of str
        The statements that name `project_file…` or `job_versions`, in order.
    """
    seen: list[str] = []
    engine = session.get_bind()

    def record(conn: object, cursor: object, statement: str, *rest: object) -> None:
        if "project_file" in statement or "job_versions" in statement:
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return seen


_OPENED: list[list[str]] = []
"""The lists of the active `_opens` contexts; the hook appends to the innermost."""
_HOOK = {"installed": False}
"""Whether the audit hook is installed: a hook cannot be removed, so it is installed once."""


def _hook(name: str, args: tuple[object, ...]) -> None:
    """Note every `open` audit event while an `_opens` context is active.

    Parameters
    ----------
    name
        The audit event.
    args
        Its arguments; the first of `open` is the path.
    """
    if name == "open" and _OPENED:
        _OPENED[-1].append(str(args[0]))


@contextlib.contextmanager
def _opens() -> Generator[list[str]]:
    """Collect every file opened inside the context (`builtins.open`, `os.open`, `Path`…).

    Yields
    ------
    list of str
        The opened paths.
    """
    if not _HOOK["installed"]:
        sys.addaudithook(_hook)
        _HOOK["installed"] = True
    seen: list[str] = []
    _OPENED.append(seen)
    try:
        yield seen
    finally:
        _OPENED.remove(seen)


def _opens_sees_an_open(tmp_path: Path) -> bool:
    """Show that `_opens` is live: an open of a scratch file inside it is listed.

    Parameters
    ----------
    tmp_path
        A scratch directory.

    Returns
    -------
    bool
        Whether the scratch file was seen.
    """
    probe = tmp_path / "probe.txt"
    with _opens() as seen:
        probe.write_text("x")
    return str(probe) in seen


# --- who may ask --------------------------------------------------------------------------------


def test_definition_needs_read_table(session: Session) -> None:
    _world(session)
    stranger = _person(session, "stranger")
    with pytest.raises(PermissionDenied):
        table_definition(session, GrantAuthorization(session), stranger, F_REF)


def test_definition_file_needs_read_table(session: Session) -> None:
    _world(session)
    with pytest.raises(PermissionDenied):
        _file(session, _person(session, "stranger"))


# --- the location ---------------------------------------------------------------------------------


def test_definition_gives_the_location_to_a_reader_of_the_table(session: Session) -> None:
    _world(session)
    version = session.scalars(select(JobVersion)).one()
    got = table_definition(
        session, GrantAuthorization(session), _person(session, "t", "gold.f"), F_REF
    )
    assert got == dataclasses.replace(
        NOT_DEFINED,
        defined=True,
        repository="analytics",
        path="assets/gold/f.sql",
        commit="a" * 40,
        line=1,
        project_version_id=version.id,
        deployed_at=version.created_at,
        browse_url=f"https://github.com/acme/analytics/blob/{'a' * 40}/assets/gold/f.sql#L1",
    )


def test_not_defined_is_empty() -> None:
    assert dataclasses.astuple(NOT_DEFINED) == (False, None, None, None, None, None, None, None)


def test_definition_reads_no_manifest_for_a_recorded_version(session: Session) -> None:
    _world(session)
    analyst = _analyst(session)
    statements = _statements_of(
        session, lambda: table_definition(session, GrantAuthorization(session), analyst, F_REF)
    )
    assert statements
    assert not any("manifest_json" in s for s in statements)


def test_an_older_version_answers_not_recorded_with_its_location(session: Session) -> None:
    # a version deployed before Lakana kept project files: no rows, a manifest with the path
    _world(session)
    session.execute(delete(ProjectFile))
    session.execute(
        update(JobVersion).values(
            manifest_json={
                "assets": [
                    "junk",
                    {"table": "gold.g", "path": "assets/gold/g.sql"},
                    {"table": "gold.f", "path": "assets/gold/f.sql"},
                ]
            }
        )
    )
    session.commit()
    got = _file(session, _analyst(session))
    assert (got.definition.path, got.definition.line, got.definition.commit) == (
        "assets/gold/f.sql",
        1,
        "a" * 40,
    )
    assert got.definition.browse_url is not None
    assert (got.content, got.reason, got.message) == (
        None,
        DefinitionReason.NOT_RECORDED,
        NOT_RECORDED_MESSAGE,
    )


@pytest.mark.parametrize(
    "manifest",
    [
        [],
        {"assets": "junk"},
        {"assets": [{"table": "gold.f", "path": 7}]},
    ],
)
def test_a_manifest_without_a_usable_entry_is_not_defined(
    session: Session, manifest: object
) -> None:
    _world(session)
    session.execute(delete(ProjectFile))
    session.execute(update(JobVersion).values(manifest_json=manifest))
    session.commit()
    got = _file(session, _analyst(session))
    assert (got.definition, got.content, got.reason, got.message) == (NOT_DEFINED, None, None, None)


def test_a_version_whose_file_was_not_recorded_names_the_next_step(session: Session) -> None:
    # ruling 19: the current version's manifest has gold.f, but its file has no row (a
    # reused version whose normalized SQL no longer matches today's parse)
    _world(session)
    session.execute(delete(ProjectFile))
    session.commit()
    got = _file(session, _analyst(session))
    assert got.reason is DefinitionReason.NOT_RECORDED
    assert got.definition.path == "assets/gold/f.sql"
    assert got.message == NOT_RECORDED_MESSAGE
    assert "Deploy a new commit to record the file" in got.message


def test_definition_shows_the_deployed_commit_after_a_newer_push(session: Session) -> None:
    _world(session)
    current = session.scalars(select(JobVersion)).one()
    # a newer version of the repository, recorded but not deployed here
    deploy_files(session, "dev", "analytics", [_rec(body="SELECT 2\n")], sha="b" * 40)
    session.execute(update(EnvironmentDeployment).values(current_job_version_id=current.id))
    session.commit()
    got = _file(session, _analyst(session))
    assert (got.definition.commit, got.content) == ("a" * 40, REC.text)


def test_definition_follows_a_rollback(session: Session) -> None:
    _world(session)
    first = session.scalars(select(JobVersion)).one()
    deploy_files(session, "dev", "analytics", [_rec(body="SELECT 2\n")], sha="b" * 40)
    analyst = _analyst(session)
    assert _file(session, analyst).definition.commit == "b" * 40
    session.execute(update(EnvironmentDeployment).values(current_job_version_id=first.id))
    session.commit()
    got = _file(session, analyst)
    assert (got.definition.commit, got.definition.deployed_at, got.content) == (
        "a" * 40,
        first.created_at,
        REC.text,
    )


def test_a_row_of_a_version_that_is_not_current_is_never_served(session: Session) -> None:
    _world(session)
    # the next version of the same repository no longer defines gold.f
    deploy_files(session, "dev", "analytics", [_rec("gold.other")], sha="b" * 40)
    # another repository's version that is not current anywhere
    other = deploy_files(session, "dev", "other", [REC], sha="c" * 40)
    session.execute(
        delete(EnvironmentDeployment).where(
            EnvironmentDeployment.repository_id == other.repository_id
        )
    )
    session.commit()
    got = _file(session, _analyst(session))
    assert (got.definition, got.content, got.reason) == (NOT_DEFINED, None, None)


def test_a_row_whose_table_digest_collides_is_not_served_for_another_table(
    session: Session,
) -> None:
    # a forged row of gold.x carrying the digest of gold.f: the name rules the collision out
    _tables(session, "gold.x")
    _world(session, _rec("gold.x", "silver.a"))
    session.execute(update(ProjectFile).values(table_sha256=text_digest("gold.f")))
    session.commit()
    got = _file(session, _analyst(session))
    assert (got.definition, got.content) == (NOT_DEFINED, None)


def test_a_dotted_legacy_namespace_does_not_take_another_tables_file(session: Session) -> None:
    # `["a.b"].c` (a namespace from before dots were refused) and `["a", "b"].c` share the
    # dotted name a.b.c; the file is deployed for the second one only
    ensure_table(session, "dev", "a.b", "c")
    ensure_table(session, "dev", NAMESPACE_SEPARATOR.join(["a", "b"]), "c")
    deploy_files(session, "dev", "analytics", [_rec("a.b.c")])
    legacy = TableRef("dev", NamespacePath.from_parts(["a.b"], allow_dots=True), "c")
    got = table_definition_file(
        session,
        GrantAuthorization(session),
        _analyst(session),
        legacy,
        session_factory=sessions_like(session),
        window_minutes=60,
    )
    assert (got.definition, got.content) == (NOT_DEFINED, None)
    assert _source_viewed(session) == []


def test_a_table_in_a_three_level_namespace_is_found(session: Session) -> None:
    ensure_table(session, "dev", NAMESPACE_SEPARATOR.join(["lake", "raw"]), "orders")
    deploy_files(session, "dev", "analytics", [_rec("lake.raw.orders")])
    got = _file(session, _analyst(session), "lake.raw.orders")
    assert (got.definition.path, got.content) == ("assets/lake/raw/orders.sql", REC.text)


def test_definition_of_a_dropped_table_is_404(session: Session) -> None:
    _world(session)
    analyst = _analyst(session)
    session.execute(delete(Table).where(Table.name == "f"))
    session.commit()
    with pytest.raises(NotFoundError, match="Table 'f' not found in gold"):
        _file(session, analyst)


def test_definition_of_a_renamed_table_is_not_defined(session: Session) -> None:
    _world(session)
    session.execute(update(Table).where(Table.name == "f").values(name="g"))
    session.commit()
    got = _file(session, _analyst(session), "gold.g")
    assert got.definition == NOT_DEFINED


def test_definition_after_undeploy_is_not_defined(session: Session) -> None:
    _world(session)
    session.execute(delete(EnvironmentDeployment))
    session.commit()
    analyst = _analyst(session)
    assert table_definition(session, GrantAuthorization(session), analyst, F_REF) == NOT_DEFINED


def test_a_local_repository_location_has_no_link(session: Session) -> None:
    _world(session, kind=RepositoryKind.LOCAL, url="/srv/git/analytics")
    got = _file(session, _analyst(session))
    assert (got.definition.repository, got.definition.browse_url, got.content) == (
        "analytics",
        None,
        REC.text,
    )


# --- the content gate -----------------------------------------------------------------------------


def test_a_table_only_grantee_gets_the_location_without_content(session: Session) -> None:
    _world(session)
    got = _file(session, _person(session, "t", "gold.f", "silver.a"))
    assert got.definition.path == "assets/gold/f.sql" and got.definition.browse_url is not None
    assert (got.content, got.reason, got.message) == (
        None,
        DefinitionReason.RESTRICTED,
        RESTRICTED_MESSAGE,
    )


def test_an_environment_reader_gets_the_content(session: Session) -> None:
    _world(session)
    got = _file(session, _analyst(session))
    assert (got.content, got.bytes, got.reason, got.message) == (REC.text, REC.bytes, None, None)


def test_a_reader_of_the_environment_and_every_gate_table_gets_the_content(
    session: Session,
) -> None:
    _world(session)
    got = _file(session, _person(session, "r", "gold.f", "silver.a", environment=True))
    assert got.content == REC.text


def test_the_content_is_returned_exactly(session: Session) -> None:
    body = "SELECT 'é€日本' AS a -- 👩‍💻\n"
    _world(session, _rec(body=body))
    got = _file(session, _analyst(session))
    assert (got.content, got.bytes) == (body, len(body.encode()))


def test_a_model_reference_to_an_unreadable_table_hides_the_file(session: Session) -> None:
    # the front matter's model reference targets silver.secret, which the reader may not read
    _tables(session, "silver.secret")
    _world(session, _rec("gold.f", "silver.a", "silver.secret"))
    got = _file(session, _person(session, "r", "gold.f", "silver.a", environment=True))
    assert _hidden(got)


def test_a_python_reference_to_an_unreadable_table_hides_the_file(session: Session) -> None:
    # `@asset(references=…)` names silver.secret
    body = "@asset(references={'id': 'silver.secret.id'})\ndef f(): ...\n"
    _world(session, _rec("gold.f", "silver.secret", body=body))
    got = _file(session, _person(session, "r", "gold.f", environment=True))
    assert _hidden(got)


def test_a_python_input_to_an_unreadable_table_hides_the_file(session: Session) -> None:
    # `inputs={'a': 'silver.a'}`; the reader holds no grant on silver.a
    body = "@asset(inputs={'a': 'silver.a'})\ndef f(a): ...\n"
    _world(session, _rec("gold.f", "silver.a", body=body))
    got = _file(session, _person(session, "r", "gold.f", environment=True))
    assert _hidden(got)


def test_a_raw_file_read_hides_the_file(session: Session) -> None:
    _world(session, _rec("gold.f", "silver.a", raw=True))
    assert _hidden(_file(session, _analyst(session)))


@pytest.mark.parametrize("stored", ["gold.f", [1], {"gold.f": True}])
def test_a_gate_set_that_is_not_a_list_of_names_hides_the_file(
    session: Session, stored: object
) -> None:
    _world(session)
    session.execute(update(ProjectFile).values(gate_tables=stored))
    session.commit()
    assert _hidden(_file(session, _analyst(session)))


def test_an_old_gate_version_hides_the_file(session: Session) -> None:
    _world(session, gate_version=0)
    got = _file(session, _analyst(session))
    assert got.reason is DefinitionReason.NOT_RECORDED
    assert (got.content, got.message) == (None, NOT_RECORDED_MESSAGE)


def test_a_stale_row_answers_not_recorded_even_to_a_table_only_reader(session: Session) -> None:
    # ruling 13: a reader who would fail READ_ENVIRONMENT and silver.a still gets not_recorded
    _world(session, gate_version=0)
    got = _file(session, _person(session, "t", "gold.f"))
    assert (got.content, got.reason, got.message) == (
        None,
        DefinitionReason.NOT_RECORDED,
        NOT_RECORDED_MESSAGE,
    )


def test_a_row_from_a_newer_gate_version_answers_not_recorded(session: Session) -> None:
    # after a code rollback, a row written under a gate this release does not know is not trusted
    _world(session, gate_version=GATE_VERSION + 1)
    got = _file(session, _analyst(session))
    assert (got.content, got.reason) == (None, DefinitionReason.NOT_RECORDED)


def test_a_reader_with_a_mask_gets_no_content(session: Session) -> None:
    _world(session)
    analyst = _analyst(session)
    _policy(session, "mask", analyst, "gold.f")
    assert _hidden(_file(session, analyst))


def test_a_reader_with_a_row_filter_on_an_input_gets_no_content(session: Session) -> None:
    _world(session)
    analyst = _analyst(session)
    _policy(session, "filter", analyst, "silver.a")
    assert _hidden(_file(session, analyst))


def test_an_unreadable_policy_on_a_gate_table_hides_the_file(session: Session) -> None:
    _world(session)
    analyst = _analyst(session)
    _policy(session, "mask", analyst, "silver.a", binding="bogus")
    assert _hidden(_file(session, analyst))


def test_a_mask_behind_a_view_the_file_reads_hides_the_file(session: Session) -> None:
    # silver.a is a view: its base tables (and their masks) are not in the gate set
    _world(session)
    _retype(session, "silver.a", TableType.VIEW)
    assert _hidden(_file(session, _analyst(session)))


def test_a_table_replaced_by_a_view_after_the_deploy_hides_the_file(session: Session) -> None:
    _world(session)
    analyst = _analyst(session)
    assert _file(session, analyst).content == REC.text
    _retype(session, "silver.a", TableType.VIEW)
    assert _hidden(_file(session, analyst))


def test_a_view_assets_own_file_is_shown_without_a_policy_on_its_base_tables(
    session: Session,
) -> None:
    _world(session)
    _retype(session, "gold.f", TableType.VIEW)
    assert _file(session, _analyst(session)).content == REC.text


def test_a_view_assets_own_file_is_hidden_when_a_mask_applies_to_a_base_table(
    session: Session,
) -> None:
    _world(session)
    _retype(session, "gold.f", TableType.VIEW)
    analyst = _analyst(session)
    _policy(session, "mask", analyst, "silver.a")
    assert _hidden(_file(session, analyst))


def test_a_forged_gate_set_without_the_defined_table_still_checks_its_mask(
    session: Session,
) -> None:
    # a forged row whose gate set leaves out gold.f; the reader has a mask on gold.f
    forged = dataclasses.replace(REC, gate_tables=("silver.a",))
    _world(session, forged)
    analyst = _analyst(session)
    _policy(session, "mask", analyst, "gold.f")
    assert _hidden(_file(session, analyst))


def test_a_gate_name_that_is_not_a_table_name_hides_the_file(session: Session) -> None:
    _world(session, _rec("gold.f", "nodot"))
    assert _hidden(_file(session, _analyst(session)))


def test_a_gate_table_missing_at_read_time_does_not_hide_the_file(session: Session) -> None:
    # silver.later is not built yet; the viewer's grant covers its name
    _world(session, _rec("gold.f", "silver.a", "silver.later"))
    assert _file(session, _analyst(session)).content == REC.text


def test_a_policy_that_does_not_apply_to_the_reader_does_not_hide_the_file(
    session: Session,
) -> None:
    _world(session)
    _policy(session, "mask", _analyst(session, "someone_else"), "silver.a")
    assert _file(session, _analyst(session)).content == REC.text


def test_restricted_answers_are_identical_for_each_failed_condition(session: Session) -> None:
    _tables(session, "silver.b", "silver.vw")
    _world(
        session,
        _rec("gold.f", "silver.a", "silver.b"),
        _rec("gold.raw", raw=True),
        _rec("gold.view_reader", "silver.vw"),
    )
    _tables(session, "gold.raw", "gold.view_reader")
    _retype(session, "silver.vw", TableType.VIEW)
    table_only = _person(session, "t", "gold.f", "silver.a", "silver.b")
    unreadable_ref = _person(session, "u", "gold.f", "silver.a", environment=True)
    analyst = _analyst(session)
    masked = _analyst(session, "masked")
    _policy(session, "filter", masked, "silver.b")
    asked = [
        (table_only, "gold.f"),
        (unreadable_ref, "gold.f"),
        (analyst, "gold.raw"),
        (masked, "gold.f"),
        (analyst, "gold.view_reader"),
    ]
    answers = {_without_definition(_file(session, p, dotted)) for p, dotted in asked}
    assert answers == {(None, None, DefinitionReason.RESTRICTED, RESTRICTED_MESSAGE)}
    assert _file(session, analyst).content == REC.text


# --- size and the stored text ---------------------------------------------------------------------


def test_a_file_over_the_limit_is_not_returned(session: Session) -> None:
    _world(session)
    session.execute(update(ProjectFile).values(bytes=SOURCE_FILE_MAX_BYTES + 1))
    session.commit()
    analyst = _analyst(session)
    answers: list[TableDefinitionFile] = []
    statements = _statements_of(session, lambda: answers.append(_file(session, analyst)))
    (got,) = answers
    assert (got.content, got.bytes, got.reason, got.message) == (
        None,
        None,
        DefinitionReason.TOO_LARGE,
        TOO_LARGE_MESSAGE,
    )
    assert not any("project_file_texts" in s for s in statements)
    assert _source_viewed(session) == []


def test_a_file_at_the_limit_is_returned(session: Session) -> None:
    _world(session)
    session.execute(update(ProjectFile).values(bytes=SOURCE_FILE_MAX_BYTES))
    session.commit()
    assert _file(session, _analyst(session)).content == REC.text


def test_a_missing_text_answers_not_recorded(session: Session) -> None:
    _world(session)
    session.commit()
    session.execute(text("PRAGMA foreign_keys = OFF"))
    session.execute(delete(ProjectFileText))
    session.commit()
    session.execute(text("PRAGMA foreign_keys = ON"))
    got = _file(session, _analyst(session))
    assert (got.content, got.reason, got.message) == (
        None,
        DefinitionReason.NOT_RECORDED,
        NOT_RECORDED_MESSAGE,
    )
    assert _source_viewed(session) == []


def test_a_forged_path_in_project_files_is_never_opened(session: Session, tmp_path: Path) -> None:
    forged = {"../x": "gold.x1", "/etc/passwd": "gold.x2", "%2e%2e/y": "gold.x3"}
    _tables(session, "silver.a", *forged.values())
    deploy_files(
        session,
        "dev",
        "analytics",
        [dataclasses.replace(_rec(table, "silver.a"), path=path) for path, table in forged.items()],
    )
    analyst = _analyst(session)
    with _opens() as opened:
        for path, table in forged.items():
            got = _file(session, analyst, table)
            assert got.definition.path == path and got.content == REC.text
    assert not [p for p in opened if any(bad in p for bad in ("passwd", "../x", "%2e%2e"))]
    assert _opens_sees_an_open(tmp_path)


# --- the audit ------------------------------------------------------------------------------------


def test_reading_a_file_writes_source_viewed_once_per_window(session: Session) -> None:
    _world(session)
    analyst = _analyst(session)
    _file(session, analyst)
    _file(session, analyst)
    events = _source_viewed(session)
    assert len(events) == 1
    assert events[0].principal_id == analyst.id
    assert events[0].detail == {
        "repository": "analytics",
        "path": "assets/gold/f.sql",
        "commit": "a" * 40,
    }
    assert (events[0].securable_table, events[0].securable_namespace) == ("f", "gold")
    _file(session, analyst, window_minutes=0)
    assert len(_source_viewed(session)) == 2


def test_a_new_commit_writes_source_viewed_again(session: Session) -> None:
    _world(session)
    analyst = _analyst(session)
    _file(session, analyst)
    deploy_files(session, "dev", "analytics", [REC], sha="b" * 40)
    _file(session, analyst)
    assert [e.detail["commit"] for e in _source_viewed(session)] == ["a" * 40, "b" * 40]


def test_a_restricted_answer_writes_no_source_viewed(session: Session) -> None:
    _world(session)
    assert _hidden(_file(session, _person(session, "t", "gold.f", "silver.a")))
    assert _source_viewed(session) == []


def test_a_failed_audit_write_returns_no_content(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _world(session)
    analyst = _analyst(session)

    def refuse(*args: object, **kwargs: object) -> None:
        """Fail as a full disk would.

        Parameters
        ----------
        *args
            Ignored.
        **kwargs
            Ignored.

        Raises
        ------
        OperationalError
            Always.
        """
        raise OperationalError("x", {}, Exception())

    monkeypatch.setattr(AuditService, "record", refuse)
    with pytest.raises(AuditUnavailableError, match="a read of a project file is always recorded"):
        _file(session, analyst)


# --- the same gate on a project version (#560) ----------------------------------------------------

_CHECK_PATH = "checks/gold/f.sql"
"""The path of the check `_with_sql` adds."""


def _with_sql(session: Session, *checks: str) -> JobVersion:
    """Give the current version's assets their SQL and references, and add checks on `gold.f`.

    Parameters
    ----------
    session
        Database session; commits.
    *checks
        The SQL of each check, all on `gold.f` at `_CHECK_PATH`.

    Returns
    -------
    JobVersion
        The current version.
    """
    version = session.scalars(select(JobVersion).order_by(JobVersion.created_at.desc())).first()
    assert version is not None
    gates = {
        row.table_name: row.gate_tables
        for row in session.scalars(
            select(ProjectFile).where(ProjectFile.job_version_id == version.id)
        )
    }
    assets = []
    for entry in version.manifest_json["assets"]:
        others = [name for name in gates.get(entry["table"], []) if name != entry["table"]]
        assets.append(
            {
                **entry,
                "sql": f"SELECT a FROM {', '.join(others) or 'silver.a'}",
                "references": others,
            }
        )
    version.manifest_json = {
        "assets": assets,
        "checks": [
            {"name": f"c{i}", "table": "gold.f", "check": "custom", "path": _CHECK_PATH, "sql": sql}
            for i, sql in enumerate(checks)
        ],
    }
    store_spans(session, version_spans(version_texts(version.manifest_json, []))[0])
    session.commit()
    return version


def _version(
    session: Session,
    p: PrincipalRef,
    *,
    window_minutes: int = 60,
    session_factory: Callable[[], Session] | None = None,
    sql: bool = True,
    entry: tuple[Literal["asset", "check"], str] | None = None,
) -> JobVersionView:
    """Ask for the current project version of `dev` as `p`.

    Parameters
    ----------
    session
        Database session.
    p
        The reader.
    window_minutes
        The audit window.
    session_factory
        Given, the sessions the audit uses.
    sql
        `False` asks for no SQL at all.
    entry
        Given, the one asset or check whose SQL is asked for.

    Returns
    -------
    JobVersionView
        The answer.
    """
    version = session.scalars(select(JobVersion).order_by(JobVersion.created_at.desc())).first()
    assert version is not None
    return DeployService(session, GrantAuthorization(session)).job_version(
        p,
        "dev",
        version.id,
        window_minutes=window_minutes,
        session_factory=session_factory,
        sql=sql,
        entry=entry,
    )


def _asset(view: JobVersionView, table: str = "gold.f") -> dict[str, object]:
    """Find an asset's entry in a version's manifest.

    Parameters
    ----------
    view
        The answer.
    table
        The asset's table.

    Returns
    -------
    dict
        The entry.
    """
    [entry] = [e for e in view.manifest["assets"] if e["table"] == table]
    return entry


def _content_withheld(entry: dict[str, object], reason: DefinitionReason) -> bool:
    """Tell whether an asset or check entry holds no SQL and names `reason`.

    Parameters
    ----------
    entry
        The entry.
    reason
        The expected reason.

    Returns
    -------
    bool
        Whether `sql` and `normalized_sql` are gone and the reason and its message are set.
    """
    message = {
        DefinitionReason.RESTRICTED: RESTRICTED_MESSAGE,
        DefinitionReason.NOT_RECORDED: NOT_RECORDED_MESSAGE,
    }[reason]
    return (
        "sql" not in entry
        and "normalized_sql" not in entry
        and entry["content_reason"] == reason.value
        and entry["content_message"] == message
    )


def test_a_project_version_shows_sql_to_a_reader_who_passes_the_gate(session: Session) -> None:
    _world(session)
    _with_sql(session)
    analyst = _analyst(session)
    entry = _asset(_version(session, analyst))
    assert entry["sql"] == "SELECT a FROM silver.a"
    assert entry["normalized_sql"] == REC.normalized_sql
    assert (entry["content_reason"], entry["content_message"]) == (None, None)
    [event] = _source_viewed(session)
    assert event.principal_id == analyst.id
    assert event.detail == {"repository": "analytics", "path": REC.path, "commit": "a" * 40}
    assert (event.securable_namespace, event.securable_table) == ("gold", "f")


@pytest.mark.parametrize(
    ("kind", "table"),
    [("mask", "silver.a"), ("filter", "silver.a"), ("mask", "gold.f"), ("filter", "gold.f")],
)
def test_a_project_version_withholds_sql_from_a_reader_under_a_policy(
    session: Session, kind: str, table: str
) -> None:
    _world(session)
    _with_sql(session)
    analyst = _analyst(session)
    _policy(session, kind, analyst, table)
    entry = _asset(_version(session, analyst))
    assert _content_withheld(entry, DefinitionReason.RESTRICTED)
    # The reader may read every table it names, so the rest of the entry stays.
    assert entry["references"] == ["silver.a"] and entry["hidden_references"] == 0
    assert _source_viewed(session) == []


def test_a_project_version_withholds_sql_of_a_file_that_reads_a_raw_path(
    session: Session,
) -> None:
    _world(session, _rec("gold.f", "silver.a", raw=True))
    _with_sql(session)
    assert _content_withheld(
        _asset(_version(session, _analyst(session))), DefinitionReason.RESTRICTED
    )
    assert _source_viewed(session) == []


def test_a_project_version_withholds_sql_from_a_reader_who_may_not_read_an_input(
    session: Session,
) -> None:
    _world(session)
    _with_sql(session)
    reader = _person(session, "r", "gold.f", environment=True)
    entry = _asset(_version(session, reader))
    assert _content_withheld(entry, DefinitionReason.RESTRICTED)
    assert "references" not in entry and entry["hidden_references"] == 1
    assert _source_viewed(session) == []


def test_a_project_version_without_a_current_file_row_answers_not_recorded(
    session: Session,
) -> None:
    _world(session, gate_version=GATE_VERSION - 1)
    _with_sql(session)
    entry = _asset(_version(session, _analyst(session)))
    assert _content_withheld(entry, DefinitionReason.NOT_RECORDED)
    session.execute(delete(ProjectFile))
    session.commit()
    entry = _asset(_version(session, _analyst(session, "other")))
    assert _content_withheld(entry, DefinitionReason.NOT_RECORDED)
    assert _source_viewed(session) == []


def test_a_project_version_applies_the_gate_per_file(session: Session) -> None:
    _tables(session, "silver.b", "gold.g")
    _world(session, _rec("gold.f", "silver.a"), _rec("gold.g", "silver.b"))
    _with_sql(session)
    analyst = _analyst(session)
    _policy(session, "mask", analyst, "silver.b")
    view = _version(session, analyst)
    assert _asset(view, "gold.f")["sql"] == "SELECT a FROM silver.a"
    assert _content_withheld(_asset(view, "gold.g"), DefinitionReason.RESTRICTED)
    assert [(e.securable_table, e.detail["path"]) for e in _source_viewed(session)] == [
        ("f", "assets/gold/f.sql")
    ]


def test_a_project_version_records_source_viewed_once_per_window(session: Session) -> None:
    _world(session)
    _with_sql(session)
    analyst = _analyst(session)
    _version(session, analyst)
    _version(session, analyst)
    # Defined in shares the window: the same reader, table and commit.
    _file(session, analyst)
    assert len(_source_viewed(session)) == 1
    _version(session, analyst, window_minutes=0)
    assert len(_source_viewed(session)) == 2


def test_a_project_version_whose_audit_fails_returns_nothing(session: Session) -> None:
    _world(session)
    _with_sql(session)

    def broken() -> Session:
        """Fail to open a session, as a lost database would.

        Raises
        ------
        OperationalError
            Always.
        """
        raise OperationalError("x", {}, Exception())

    with pytest.raises(AuditUnavailableError, match="a read of a project file is always recorded"):
        _version(session, _analyst(session), session_factory=broken)
    # A reader who sees no SQL needs no audit row, so the failure does not touch them.
    reader = _person(session, "r", "gold.f", environment=True)
    _asset(_version(session, reader, session_factory=broken))


def test_a_project_version_withholds_a_checks_sql_from_a_reader_under_a_policy(
    session: Session,
) -> None:
    _world(session)
    _with_sql(session, "SELECT * FROM silver.a WHERE a IS NULL")
    analyst = _analyst(session)
    _policy(session, "filter", analyst, "silver.a")
    [check] = _version(session, analyst).manifest["checks"]
    assert _content_withheld(check, DefinitionReason.RESTRICTED)
    assert check["references"] == ["silver.a"] and check["hidden_references"] == 0
    assert _source_viewed(session) == []


def test_a_project_version_shows_a_checks_sql_that_passes_the_gate(session: Session) -> None:
    # The asset's file reads a raw path, so only the check's own file is shown and recorded.
    _world(session, _rec("gold.f", "silver.a", raw=True))
    _with_sql(session, "SELECT * FROM gold.f WHERE a IS NULL")
    analyst = _analyst(session)
    view = _version(session, analyst)
    [check] = view.manifest["checks"]
    assert check["sql"] == "SELECT * FROM gold.f WHERE a IS NULL"
    assert (check["content_reason"], check["content_message"]) == (None, None)
    assert _content_withheld(_asset(view), DefinitionReason.RESTRICTED)
    assert [e.detail["path"] for e in _source_viewed(session)] == [_CHECK_PATH]


def test_a_project_version_withholds_a_checks_sql_on_a_view(session: Session) -> None:
    _world(session)
    _tables(session, "silver.v")
    _retype(session, "silver.v", TableType.VIEW)
    _with_sql(session, "SELECT * FROM silver.v")
    [check] = _version(session, _analyst(session)).manifest["checks"]
    assert _content_withheld(check, DefinitionReason.RESTRICTED)


def test_a_project_version_withholds_a_check_without_a_usable_table_or_path(
    session: Session,
) -> None:
    _world(session)
    version = _with_sql(session, "SELECT * FROM silver.a")
    [check] = version.manifest_json["checks"]
    version.manifest_json = {
        **version.manifest_json,
        "checks": [
            {**check, "table": 1},
            {**check, "path": None},
            {**check, "table": "not a name"},
        ],
    }
    session.commit()
    checks = _version(session, _analyst(session)).manifest["checks"]
    assert [_content_withheld(c, DefinitionReason.RESTRICTED) for c in checks] == [True] * 3
    assert [e.detail["path"] for e in _source_viewed(session)] == [REC.path]


def test_a_project_version_records_each_shown_file_of_one_table(session: Session) -> None:
    # The asset file and a check file both define or check gold.f at one commit.
    _world(session)
    _with_sql(session, "SELECT * FROM gold.f WHERE a IS NULL")
    analyst = _analyst(session)
    view = _version(session, analyst)
    assert view.manifest["checks"][0]["sql"] and _asset(view)["sql"]
    assert sorted(e.detail["path"] for e in _source_viewed(session)) == [REC.path, _CHECK_PATH]
    _version(session, analyst)
    _file(session, analyst)
    assert len(_source_viewed(session)) == 2


def test_a_check_on_a_view_is_withheld_under_a_policy_on_a_base_table(session: Session) -> None:
    _world(session)
    _tables(session, "silver.v")
    _retype(session, "silver.v", TableType.VIEW)
    version = _with_sql(session, "SELECT * FROM silver.v WHERE a = 42")
    [check] = version.manifest_json["checks"]
    version.manifest_json = {**version.manifest_json, "checks": [{**check, "table": "silver.v"}]}
    session.commit()
    analyst = _analyst(session)
    _policy(session, "filter", analyst, "silver.a")
    [shown] = _version(session, analyst).manifest["checks"]
    assert _content_withheld(shown, DefinitionReason.RESTRICTED)


def test_a_check_that_reads_a_file_is_withheld(session: Session) -> None:
    # A quoted name is a file path, though it looks like the table silver.a.
    _world(session)
    _with_sql(session, "SELECT * FROM 'silver.a'")
    [check] = _version(session, _analyst(session)).manifest["checks"]
    assert _content_withheld(check, DefinitionReason.RESTRICTED)


def _with_sql_entries(view: JobVersionView) -> list[str]:
    """Name the entries of a version that hold SQL.

    Parameters
    ----------
    view
        The answer.

    Returns
    -------
    list of str
        The table of each asset and the name of each check with `sql` or `normalized_sql`.
    """
    return [
        entry.get("table") if kind == "assets" else entry.get("name")
        for kind in ("assets", "checks")
        for entry in view.manifest.get(kind, [])
        if "sql" in entry or "normalized_sql" in entry
    ]


_KEPT = ("content_reason", "content_message", "hidden_credentials", "credential_message")
"""What each entry says of its SQL, kept however the SQL is asked for."""


def _said(view: JobVersionView) -> list[tuple[object, ...]]:
    """Read what each entry of a version says of its SQL.

    Parameters
    ----------
    view
        The answer.

    Returns
    -------
    list of tuple
        `_KEPT` of each asset, then of each check.
    """
    return [
        tuple(entry[key] for key in _KEPT)
        for kind in ("assets", "checks")
        for entry in view.manifest.get(kind, [])
    ]


def _two_files(session: Session) -> None:
    """Deploy `gold.f` and `gold.g`, with a check on `gold.f`, all shown to a viewer of `dev`."""
    _tables(session, "silver.b", "gold.g")
    _world(session, _rec("gold.f", "silver.a"), _rec("gold.g", "silver.b"))
    _with_sql(session, "SELECT * FROM gold.f WHERE a IS NULL")


def test_a_project_version_without_sql_records_no_source_view(session: Session) -> None:
    _two_files(session)
    analyst = _analyst(session)
    bare = _version(session, analyst, sql=False)
    assert _with_sql_entries(bare) == []
    assert _source_viewed(session) == []
    assert _said(bare) == _said(_version(session, analyst))


def test_one_assets_source_answers_and_records_only_its_file(session: Session) -> None:
    _two_files(session)
    analyst = _analyst(session)
    view = _version(session, analyst, entry=("asset", "gold.g"))
    assert _with_sql_entries(view) == ["gold.g"]
    assert _asset(view, "gold.g")["sql"] == "SELECT a FROM silver.b"
    assert _said(view) == _said(_version(session, _analyst(session, "other"), sql=False))
    [event] = _source_viewed(session)
    assert (event.securable_table, event.detail["path"]) == ("g", "assets/gold/g.sql")


def test_one_checks_source_answers_and_records_only_its_file(session: Session) -> None:
    _two_files(session)
    view = _version(session, _analyst(session), entry=("check", "c0"))
    assert _with_sql_entries(view) == ["c0"]
    assert view.manifest["checks"][0]["sql"] == "SELECT * FROM gold.f WHERE a IS NULL"
    assert [e.detail["path"] for e in _source_viewed(session)] == [_CHECK_PATH]


def test_a_withheld_asset_asked_for_alone_stays_withheld(session: Session) -> None:
    _two_files(session)
    analyst = _analyst(session)
    _policy(session, "mask", analyst, "silver.b")
    view = _version(session, analyst, entry=("asset", "gold.g"))
    assert _with_sql_entries(view) == []
    assert _content_withheld(_asset(view, "gold.g"), DefinitionReason.RESTRICTED)
    assert _source_viewed(session) == []


def test_a_project_version_not_scanned_asked_for_alone_stays_withheld(session: Session) -> None:
    _tables(session, "gold.f", "silver.a")
    version = deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a")], scanned=False)
    version.manifest_json = {
        **version.manifest_json,
        "assets": [{**version.manifest_json["assets"][0], "sql": "SELECT 1"}],
    }
    session.commit()
    view = _version(session, _analyst(session), entry=("asset", "gold.f"))
    assert _with_sql_entries(view) == []
    assert _asset(view)["content_reason"] == "not_scanned"
    assert _source_viewed(session) == []


def test_one_source_hides_credentials_as_the_whole_version_does(session: Session) -> None:
    _tables(session, "gold.f", "silver.a")
    version = deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a")])
    url = "postgres://etl:" + "Tr0ub4dor3@db/x"
    sql = f"SELECT a FROM silver.a WHERE b = '{url}'"
    version.manifest_json = {
        **version.manifest_json,
        "assets": [{**version.manifest_json["assets"][0], "sql": sql}],
    }
    session.commit()
    _store_manifest_spans(session, version)
    view = _version(session, _analyst(session), entry=("asset", "gold.f"))
    entry = _asset(view)
    assert entry["sql"] == sql.replace(url, "postgres://etl:" + HIDDEN + "@db/x")
    assert "normalized_sql" not in entry
    assert entry["hidden_credentials"] == 1 and entry["credential_message"]


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (("asset", "gold.none"), "No asset 'gold.none' in this project version."),
        (("check", "c9"), "No check 'c9' in this project version."),
        # A name the request sent is escaped before it goes into the message.
        (("asset", "gold.\x00"), "No asset 'gold.\\x00' in this project version."),
    ],
)
def test_asking_for_an_unknown_entry_is_not_found(
    session: Session, entry: tuple[Literal["asset", "check"], str], message: str
) -> None:
    _two_files(session)
    with pytest.raises(NotFoundError) as caught:
        _version(session, _analyst(session), entry=entry)
    assert str(caught.value) == message
    assert _source_viewed(session) == []


def test_asking_for_no_sql_and_one_source_is_refused(session: Session) -> None:
    _two_files(session)
    with pytest.raises(ValidationError, match="at most one"):
        _version(session, _analyst(session), sql=False, entry=("asset", "gold.f"))
    assert _source_viewed(session) == []


def test_one_source_whose_audit_fails_returns_nothing(session: Session) -> None:
    _two_files(session)

    def broken() -> Session:
        """Fail to open a session, as a lost database would.

        Raises
        ------
        OperationalError
            Always.
        """
        raise OperationalError("x", {}, Exception())

    with pytest.raises(AuditUnavailableError):
        _version(session, _analyst(session), session_factory=broken, entry=("asset", "gold.f"))
    # Nothing shown, nothing to record: the failure does not touch a read without SQL.
    _version(session, _analyst(session, "other"), session_factory=broken, sql=False)


# --- which file defines a name --------------------------------------------------------------------


def _deploy(
    session: Session, environment: str, repository: str, assets: dict[str, dict[str, object]]
) -> JobVersion:
    """Deploy manifest-only assets, making `dev` first.

    Parameters
    ----------
    session
        Database session.
    environment
        The environment's name.
    repository
        The repository's name.
    assets
        See `deploy_assets`.

    Returns
    -------
    JobVersion
        The new current version.
    """
    _tables(session, "silver.seed")
    return deploy_assets(session, environment, repository, assets)


def _env_id(session: Session) -> uuid.UUID:
    """Return the id of `dev`.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    uuid.UUID
        The environment's id.
    """
    found = resolve_environment_id(session, "dev")
    assert found is not None
    return found


def test_defining_file_names_the_repository_path_and_output(session: Session) -> None:
    _deploy(
        session,
        "dev",
        "analytics",
        {
            "silver.clean": {},
            "silver.v": {"materialize": "view"},
            "models.m": {"kind": "python", "output": "artifact", "path": "assets/models/m.py"},
        },
    )
    env = _env_id(session)
    assert defining_file(session, env, "silver.clean") == DefiningFile(
        "analytics", "assets/silver/clean.sql", "table"
    )
    found = defining_file(session, env, "silver.v")
    assert found is not None and found.output == "view"
    assert defining_file(session, env, "models.m") == DefiningFile(
        "analytics", "assets/models/m.py", "artifact"
    )
    assert defining_file(session, env, "silver.none") is None


def test_two_repositories_declaring_a_name_answer_like_defined_in(session: Session) -> None:
    _deploy(session, "dev", "zeta", {"silver.clean": {}})
    _deploy(session, "dev", "alpha", {"silver.clean": {}})
    _tables(session, "silver.clean")
    found = defining_file(session, _env_id(session), "silver.clean")
    assert found is not None and found.repository == "alpha"
    got = table_definition(
        session,
        GrantAuthorization(session),
        _person(session, "t", "silver.clean"),
        TableRef.from_dotted("dev", "silver.clean"),
    )
    assert found.repository == got.repository


@pytest.mark.parametrize(
    "manifest",
    [
        [],
        {"assets": {}},
        {"assets": [{"table": "silver.clean"}]},
        {"assets": [{"table": "silver.clean", "path": 3}]},
    ],
)
def test_a_malformed_manifest_defines_nothing(session: Session, manifest: object) -> None:
    version = _deploy(session, "dev", "analytics", {"silver.clean": {}})
    version.manifest_json = cast("Any", manifest)
    session.commit()
    assert defining_file(session, _env_id(session), "silver.clean") is None


def test_a_version_that_is_not_current_defines_nothing(session: Session) -> None:
    _deploy(session, "dev", "analytics", {"silver.clean": {}})
    _deploy(session, "dev", "analytics", {"silver.other": {}})
    assert defining_file(session, _env_id(session), "silver.clean") is None


@pytest.mark.parametrize(
    ("kind", "output", "expected"),
    [
        ("TABLE", "table", True),
        ("TABLE", "view", True),
        ("VIEW", "view", True),
        ("ICEBERG", "table", True),
        ("ARTIFACT", "artifact", True),
        ("TABLE", "artifact", False),
        ("ARTIFACT", "table", False),
        ("EXTERNAL", "table", False),
    ],
)
def test_owned_by_git_matches_kinds(kind: str, output: str, expected: bool) -> None:
    assert owned_by_git(DefiningFile("r", "p", cast("Any", output)), kind) is expected


def test_owned_by_git_is_false_for_no_file() -> None:
    assert owned_by_git(None, "TABLE") is False


def test_deployed_entries_carry_the_manifest_entry(session: Session) -> None:
    _deploy(
        session,
        "dev",
        "analytics",
        {"models.m": {"kind": "python", "output": "artifact", "keep_versions": 3}},
    )
    env = _env_id(session)
    [(file, entry)] = deployed_entries(session, env).values()
    assert file == deployed_definitions(session, env)["models.m"]
    assert entry["keep_versions"] == 3


def test_a_legacy_dotted_name_is_defined_by_nothing(session: Session) -> None:
    # `["a.b"].c` shares its name `a.b.c` with `["a", "b"].c`; a deploy names the latter.
    _deploy(session, "dev", "analytics", {"a.b.c": {}})
    env = _env_id(session)
    legacy = TableRef("dev", NamespacePath.from_parts(["a.b"], allow_dots=True), "c")
    plain = TableRef.from_dotted("dev", "a.b.c")
    assert defining_ref(session, env, legacy) is None
    assert defining_ref(session, env, plain) == defining_file(session, env, "a.b.c")
    definitions = deployed_definitions(session, env)
    assert definition_for(definitions, legacy) is None
    assert definition_for(definitions, plain) == definitions["a.b.c"]


_AWS = "AKIA" + "Z3MXQ7LPV2KDT4NB"
"""A made-up AWS key id, put together so that the repository's gitleaks scan finds none."""


def test_a_value_that_looks_like_a_credential_is_shown_hidden_with_a_note(
    session: Session,
) -> None:
    """Only the stored span is replaced; the line, the stored text and an excused line stay."""
    excused = f"SELECT '{_AWS}' AS j -- lakana: not-a-secret\n"
    body = f"SELECT a, '{_AWS}' AS k FROM silver.a\n{excused}"
    _tables(session, "gold.f", "silver.a")
    deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a", body=body)])
    got = _file(session, _analyst(session))
    assert got.content == f"SELECT a, '{HIDDEN}' AS k FROM silver.a\n{excused}"
    assert got.bytes == len(got.content.encode())
    assert got.hidden_credentials == 1
    assert got.hidden_message is not None
    assert got.hidden_message.startswith("1 value that looks like a credential is shown as ••••")
    assert session.scalar(select(ProjectFileText.text)) == body


def test_a_file_whose_version_was_not_scanned_yet_is_withheld(session: Session) -> None:
    """A version deployed before the scan has no record: its file is `not_scanned`, not shown."""
    _tables(session, "gold.f", "silver.a")
    deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a")], scanned=False)
    got = _file(session, _analyst(session))
    assert (got.content, got.reason, got.message) == (
        None,
        DefinitionReason.NOT_SCANNED,
        NOT_SCANNED_MESSAGE,
    )
    assert _source_viewed(session) == []


def test_a_file_a_too_slow_scan_did_not_reach_says_to_deploy_the_same_commit(
    session: Session,
) -> None:
    """The sweep's scan of the version ran out of time before the file: `scan_incomplete`.

    Defined in and the project version say so and what to do, instead of "not checked yet".
    """
    _tables(session, "gold.f", "silver.a")
    version = deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a")], scanned=False)
    version.credential_scan_json = ScanRecord(
        rules=RULE_SET, source="upgrade", too_slow=True
    ).to_json()
    version.manifest_json = {
        **version.manifest_json,
        "assets": [{**version.manifest_json["assets"][0], "sql": "SELECT 1"}],
    }
    session.commit()
    analyst = _analyst(session)
    got = _file(session, analyst)
    assert (got.content, got.reason, got.message) == (
        None,
        DefinitionReason.SCAN_INCOMPLETE,
        SCAN_INCOMPLETE_MESSAGE,
    )
    assert "Deploy the same commit again" in SCAN_INCOMPLETE_MESSAGE
    [asset] = _version(session, analyst).manifest["assets"]
    assert (asset["content_reason"], asset["content_message"]) == (
        "scan_incomplete",
        SCAN_INCOMPLETE_MESSAGE,
    )
    assert _source_viewed(session) == []


def test_a_file_an_allow_pattern_names_is_shown_as_it_is(session: Session) -> None:
    """The version's `secrets_scan: allow:` names the file: its spans are not applied."""
    body = f"SELECT a, '{_AWS}' AS k FROM silver.a\n"
    _tables(session, "gold.f", "silver.a")
    version = deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a", body=body)])
    version.credential_scan_json = ScanRecord(rules=RULE_SET, allow=("assets/gold/",)).to_json()
    session.commit()
    got = _file(session, _analyst(session))
    assert (got.content, got.hidden_credentials, got.hidden_message) == (body, 0, None)


def _store_manifest_spans(session: Session, version: JobVersion) -> None:
    """Store the spans of a version's manifest strings, as a deploy does.

    Parameters
    ----------
    session
        Database session; commits.
    version
        The version, its manifest set.
    """
    store_spans(session, version_spans(version_texts(version.manifest_json, []))[0])
    session.commit()


def test_a_project_version_hides_only_the_matched_spans(session: Session) -> None:
    """The password is hidden where it was found, not where the same word is a table name.

    The count is the same as Defined in's; `normalized_sql` is withheld, since its regenerated
    text could hold the value elsewhere; `config`, `metadata` and a check's SQL and description
    are hidden too.
    """
    _tables(session, "gold.f", "silver.a")
    version = deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a")])
    url = "postgres://etl:" + "Tr0ub4dor3@db/x"
    sql = f"SELECT a FROM silver.a WHERE b = '{url}' AND c IN (SELECT Tr0ub4dor3 FROM silver.a)"
    version.manifest_json = {
        **version.manifest_json,
        "config": {"properties": {"source": url}, "defaults": {"description": "plain"}},
        "assets": [
            {
                **version.manifest_json["assets"][0],
                "sql": sql,
                "normalized_sql": sql.upper(),
                "metadata": {"description": f"Copied from {url}"},
            }
        ],
        "checks": [
            {
                "name": "gold.f/no_key",
                "table": "gold.f",
                "check": "no_key",
                "path": "checks/gold/f/no_key.sql",
                "on_failure": "block",
                "description": f"Compares with {url}",
                "sql": f"SELECT * FROM gold.f WHERE a = '{url}'",
                "references": ["gold.f"],
            }
        ],
    }
    session.commit()
    _store_manifest_spans(session, version)
    view = _version(session, _analyst(session))
    hidden_url = "postgres://etl:" + HIDDEN + "@db/x"
    [asset] = view.manifest["assets"]
    assert asset["sql"] == sql.replace(url, hidden_url)
    assert "Tr0ub4dor3 FROM" in asset["sql"]
    assert "normalized_sql" not in asset
    assert asset["metadata"] == {"description": f"Copied from {hidden_url}"}
    assert (asset["hidden_credentials"], asset["content_reason"]) == (2, None)
    assert asset["credential_message"].startswith("2 values that look like credentials")
    assert view.manifest["config"] == {
        "properties": {"source": hidden_url},
        "defaults": {"description": "plain"},
    }
    [check] = view.manifest["checks"]
    assert check["sql"] == f"SELECT * FROM gold.f WHERE a = '{hidden_url}'"
    assert check["description"] == f"Compares with {hidden_url}"
    assert check["hidden_credentials"] == 2


def test_a_project_version_not_scanned_yet_withholds_its_texts(session: Session) -> None:
    """No record: the SQL is `not_scanned` and every string of config and metadata is null."""
    _tables(session, "gold.f", "silver.a")
    version = deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a")], scanned=False)
    version.manifest_json = {
        **version.manifest_json,
        "config": {"properties": {"source": "x"}},
        "assets": [
            {**version.manifest_json["assets"][0], "sql": "SELECT 1", "metadata": {"tags": ["a"]}}
        ],
    }
    session.commit()
    view = _version(session, _analyst(session))
    [asset] = view.manifest["assets"]
    assert "sql" not in asset and "normalized_sql" not in asset
    assert (asset["content_reason"], asset["content_message"]) == (
        "not_scanned",
        NOT_SCANNED_MESSAGE,
    )
    assert asset["metadata"] == {"tags": [None]}
    assert view.manifest["config"] == {"properties": {"source": None}}
    assert _source_viewed(session) == []


def test_defining_scan_finds_the_first_repository_that_declares_the_exact_table(
    session: Session,
) -> None:
    """Repositories by name; another's table is passed over; a legacy dotted part is no match."""
    _tables(session, "gold.f", "silver.a", "gold.g")
    deploy_files(session, "dev", "aaa", [_rec("gold.g", "silver.a")])
    version = deploy_files(session, "dev", "analytics", [_rec("gold.f", "silver.a")])
    version.credential_scan_json = ScanRecord(rules=RULE_SET).to_json()
    session.commit()
    env_id = version.environment_id
    assert defining_scan(session, env_id, F_REF) == ("assets/gold/f.sql", ScanRecord(RULE_SET))
    legacy = TableRef("dev", NamespacePath.from_parts(["gold.x"], allow_dots=True), "f")
    assert defining_scan(session, env_id, legacy) is None
    assert defining_scan(session, env_id, TableRef.from_dotted("dev", "gold.none")) is None


def test_a_shown_entry_without_sql_text_hides_nothing(session: Session) -> None:
    """An entry recorded with `normalized_sql` only counts no hidden value."""
    _world(session)
    [asset] = _version(session, _analyst(session)).manifest["assets"]
    assert "sql" not in asset
    assert (asset["content_reason"], asset["hidden_credentials"]) == (None, 0)
    assert asset["credential_message"] is None
