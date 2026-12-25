"""A view's SQL in `table show` follows the content gate of "Defined in" (#587).

`describe_table` shows a view's stored SQL only to a reader who holds READ_ENVIRONMENT, may read
every table the view references (none of them a view), and has no row filter or column mask on
any of them. A shown text is recorded as `SOURCE_VIEWED` first; a refused reader gets
`content_reason` ``restricted`` and the sentence of "Defined in".
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from unittest import mock

import pytest
from core_test_helpers import deploy_files, ensure_table
from sqlalchemy import update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_projects_definition import _analyst, _person, _policy, _rec, _source_viewed, _tables

from lakana_core.audit.service import AuditService
from lakana_core.auth import PrincipalRef
from lakana_core.catalog.service import CatalogService, TableDescription
from lakana_core.errors import AuditUnavailableError
from lakana_core.grants.authorization import GrantAuthorization
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import CredentialText, RowFilter, Table, TableType
from lakana_core.projects.credential_rules import RULE_SET
from lakana_core.projects.credential_scan import HIDDEN, ScanRecord, text_key
from lakana_core.projects.definition import RESTRICTED_MESSAGE, passes_content_gate
from lakana_core.storage.resolver import StorageResolver

_SQL = "SELECT a FROM silver.a JOIN gold.f USING (a)"
_VIEW = TableRef.from_dotted("dev", "gold.v")


def _view(session: Session, *references: str, sql: str = _SQL) -> None:
    """Make `gold.v`, a view over `references`, with the tables it names.

    Parameters
    ----------
    session
        Database session; commits.
    *references
        The dotted tables it references (`silver.a` and `gold.f` when none).
    sql
        Its stored SQL.
    """
    names = references or ("silver.a", "gold.f")
    ids = _tables(session, *names, "gold.v")
    session.execute(
        update(Table)
        .where(Table.id == ids["gold.v"])
        .values(
            table_type=TableType.VIEW,
            view_definition={
                "sql": sql,
                "references": [{"id": str(ids[name]), "name": name} for name in names],
                "columns": [{"name": "a", "type": "int", "nullable": True}],
            },
        )
    )
    session.commit()


def _get(session: Session, p: PrincipalRef, *, window_minutes: int | None = 60) -> TableDescription:
    """Describe `gold.v` as `table show` does.

    Parameters
    ----------
    session
        Database session.
    p
        The reader.
    window_minutes
        The audit window the route passes; `None` as an internal caller.

    Returns
    -------
    TableDescription
        The view's description.
    """
    catalog = CatalogService(session, StorageResolver(session), GrantAuthorization(session))
    return catalog.describe_table(p, _VIEW, view_sql_window_minutes=window_minutes)


def _restricted(got: TableDescription) -> bool:
    """Say whether the SQL was withheld by the content gate, the references kept.

    Parameters
    ----------
    got
        The view's description.

    Returns
    -------
    bool
        Whether `sql` is withheld with the reason and sentence of "Defined in".
    """
    return (
        got.sql is None
        and got.content_reason == "restricted"
        and got.content_message == RESTRICTED_MESSAGE
        and got.hidden_references == 0
        and len(got.references) == 2
    )


def test_a_reader_who_passes_the_gate_sees_the_sql_and_the_read_is_recorded_once(
    session: Session,
) -> None:
    _view(session)
    analyst = _analyst(session)

    got = _get(session, analyst)
    again = _get(session, analyst)

    assert (got.sql, got.content_reason, got.content_message) == (_SQL, None, None)
    assert again.sql == _SQL
    [row] = _source_viewed(session)
    assert row.principal_id == analyst.id
    assert (row.securable_namespace, row.securable_table) == ("gold", "v")
    assert row.detail == {"view_sql_sha256": hashlib.sha256(_SQL.encode()).hexdigest()}


def test_a_reader_without_read_environment_gets_no_sql(session: Session) -> None:
    _view(session)
    reader = _person(session, "t", "gold.v", "silver.a", "gold.f")

    assert _restricted(_get(session, reader))
    assert _source_viewed(session) == []


def test_a_row_filter_on_a_referenced_table_hides_the_sql(session: Session) -> None:
    _view(session)
    analyst = _analyst(session)
    _policy(session, "filter", analyst, "silver.a")

    assert _restricted(_get(session, analyst))
    assert _source_viewed(session) == []


def test_a_column_mask_on_a_referenced_table_hides_the_sql(session: Session) -> None:
    _view(session)
    analyst = _analyst(session)
    _policy(session, "mask", analyst, "gold.f")

    assert _restricted(_get(session, analyst))


def test_a_view_among_the_references_hides_the_sql(session: Session) -> None:
    _view(session)
    session.execute(update(Table).where(Table.name == "a").values(table_type=TableType.VIEW))
    session.commit()

    assert _restricted(_get(session, _analyst(session)))


def test_a_file_read_in_the_sql_hides_it(session: Session) -> None:
    _view(session, "gold.f", sql="SELECT a FROM gold.f UNION ALL SELECT a FROM 'x.parquet'")
    got = _get(session, _analyst(session))
    assert got.sql is None and got.content_reason == "restricted"


def test_an_unreadable_reference_still_counts_it_as_before(session: Session) -> None:
    _view(session)
    reader = _person(session, "r", "gold.v", "gold.f", environment=True)

    got = _get(session, reader)

    assert (got.sql, got.references, got.hidden_references, got.content_reason) == (
        None,
        (),
        1,
        None,
    )


def test_an_internal_caller_gets_no_sql_and_records_nothing(session: Session) -> None:
    _view(session)
    got = _get(session, _analyst(session), window_minutes=None)
    assert (got.sql, got.content_reason) == (None, None)
    assert _source_viewed(session) == []


def test_a_policy_on_a_reference_with_a_dot_in_its_namespace_hides_the_sql(
    session: Session,
) -> None:
    """The gate judges the reference by its id, never by its dotted name read again.

    `["a.b"].c` (a namespace from before dots were refused) reads back from `a.b.c` as the
    table `c` of `a`/`b`, which does not exist, so its row filter would be skipped.
    """
    env_id, legacy_id = ensure_table(session, "dev", "a.b", "c")
    view_id = _tables(session, "gold.v")["gold.v"]
    session.execute(
        update(Table)
        .where(Table.id == view_id)
        .values(
            table_type=TableType.VIEW,
            view_definition={
                # The text is not what the gate reads its tables from: the stored references are.
                "sql": "SELECT 1 AS a",
                "references": [{"id": str(legacy_id), "name": "a.b.c"}],
                "columns": [{"name": "a", "type": "int", "nullable": True}],
            },
        )
    )
    analyst = _analyst(session)
    session.add(
        RowFilter(
            id=uuid.uuid4(),
            principal_id=analyst.id,
            environment="dev",
            namespace="a.b",
            table="c",
            environment_id=env_id,
            table_id=legacy_id,
            created_by=analyst.id,
            created_at=datetime.now(UTC),
            binding="pending",
            expression="a = 1",
        )
    )
    session.commit()

    got = _get(session, analyst)

    assert got.sql is None and got.content_reason == "restricted"
    assert _source_viewed(session) == []


def test_the_gate_takes_a_table_ref_and_judges_its_own_policy(session: Session) -> None:
    """The located table of "Defined in" is passed as it is, not as its dotted name."""
    env_id, legacy_id = ensure_table(session, "dev", "a.b", "c")
    analyst = _analyst(session)
    legacy = TableRef("dev", NamespacePath.from_parts(["a.b"], allow_dots=True), "c")
    authz = GrantAuthorization(session)
    assert passes_content_gate(session, authz, analyst, "dev", legacy, [], False)
    session.add(
        RowFilter(
            id=uuid.uuid4(),
            principal_id=analyst.id,
            environment="dev",
            namespace="a.b",
            table="c",
            environment_id=env_id,
            table_id=legacy_id,
            created_by=analyst.id,
            created_at=datetime.now(UTC),
            binding="pending",
            expression="a = 1",
        )
    )
    session.commit()

    assert not passes_content_gate(session, authz, analyst, "dev", legacy, [], False)


def test_a_failed_audit_write_returns_no_sql(
    session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SQL is recorded before it is returned; a failed write refuses the whole read."""
    _view(session)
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
    with pytest.raises(AuditUnavailableError, match="a read of a view's SQL is always recorded"):
        _get(session, analyst)
    monkeypatch.undo()
    assert _source_viewed(session) == []


def test_a_credential_in_a_views_sql_is_scanned_once_stored_and_shown_hidden(
    session: Session,
) -> None:
    """No stored scan: the first read scans and stores it; the audit digests the SQL as shown."""
    key = "AKIA" + "Z3MXQ7LPV2KDT4NB"
    sql = f"SELECT a, '{key}' AS k FROM silver.a JOIN gold.f USING (a)"
    shown = f"SELECT a, '{HIDDEN}' AS k FROM silver.a JOIN gold.f USING (a)"
    _view(session, sql=sql)
    analyst = _analyst(session)
    got = _get(session, analyst)
    assert (got.sql, got.hidden_credentials) == (shown, 1)
    assert got.credential_message is not None
    assert session.get(CredentialText, text_key(sql)) is not None
    [row] = _source_viewed(session)
    assert row.detail == {"view_sql_sha256": hashlib.sha256(shown.encode()).hexdigest()}
    with mock.patch("lakana_core.projects.credential_texts.spans_of") as scan:
        assert _get(session, analyst).sql == shown
    scan.assert_not_called()


def test_a_views_sql_an_allow_pattern_names_is_shown_as_it_is(session: Session) -> None:
    """The declaring version's `secrets_scan: allow:` names the view's file."""
    key = "AKIA" + "Z3MXQ7LPV2KDT4NB"
    sql = f"SELECT a, '{key}' AS k FROM silver.a JOIN gold.f USING (a)"
    _view(session, sql=sql)
    version = deploy_files(session, "dev", "analytics", [_rec("gold.v", "silver.a", "gold.f")])
    version.credential_scan_json = ScanRecord(rules=RULE_SET, allow=("assets/gold/",)).to_json()
    session.commit()
    got = _get(session, _analyst(session))
    assert (got.sql, got.hidden_credentials, got.credential_message) == (sql, 0, None)


def test_a_view_shows_its_sql_when_the_scan_cannot_be_stored(
    session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """A failed write is logged; the SQL is shown hidden all the same."""
    key = "AKIA" + "Z3MXQ7LPV2KDT4NB"
    _view(session, sql=f"SELECT a, '{key}' AS k FROM silver.a JOIN gold.f USING (a)")
    with mock.patch(
        "lakana_core.catalog.service.store_spans",
        side_effect=OperationalError("x", {}, Exception("locked")),
    ):
        got = _get(session, _analyst(session))
    assert got.hidden_credentials == 1
    assert "could not be stored" in caplog.text
