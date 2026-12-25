"""A new table name may not end in two underscores and a word; Lakana keeps those (#963).

A model's tables of params and metrics are named ``<model>__params`` and ``<model>__metrics``.
So that a later table of Lakana's own never meets a user's table of the same name, a new table,
view, external table, artifact or asset name that ends in ``__`` and an ASCII word is refused.
Names with ``__`` in the middle stay valid, and so do namespace components. A name stored before
the rule stays usable until 1.0.0, and the server names each one at start-up.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pyarrow as pa
import pytest
from core_test_helpers import ARTIFACT_REF, artifact_document, artifact_service
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from test_table_location_sweep import _schema
from test_table_writes import _catalog, _ref, _write

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.reserved_names import find_reserved_names, reserved_names_warning
from lakana_core.catalog.service import CatalogService
from lakana_core.catalog.tombstones import dropped_row
from lakana_core.errors import NameReservedError, ValidationError
from lakana_core.identifiers import (
    RESERVED_SUFFIX,
    NamespacePath,
    check_new_table_name,
    refuse_reserved_suffix,
    unreserved_name,
)
from lakana_core.models import Environment, Table, WriteMode


@pytest.fixture
def catalog(session: Session, principal: PrincipalRef, tmp_path: Path) -> CatalogService:
    """Create `dev` at `tmp_path` and return a catalog over it.

    Parameters
    ----------
    session
        Database session.
    principal
        The acting principal.
    tmp_path
        The storage root.

    Returns
    -------
    CatalogService
        The catalog.
    """
    return _catalog(session, principal, tmp_path)


def _stored(session: Session, catalog: CatalogService, principal: PrincipalRef, name: str) -> None:
    """Create ``gold.plain`` and rename its row to ``gold.<name>``, as an older release stored it.

    Parameters
    ----------
    session
        Database session.
    catalog
        The catalog.
    principal
        The acting principal.
    name
        The stored name.
    """
    catalog.create_table(principal, _ref("gold.plain"), schema=_schema())
    session.execute(update(Table).where(Table.name == "plain").values(name=name))
    session.commit()


@pytest.mark.parametrize(
    ("name", "reserved"),
    [
        ("x__params", True),
        ("x__V2", True),
        ("x___a", True),
        ("__a", True),
        ("a__b_c", False),
        ("a__b c", False),
        ("x__größe", False),
        ("x__", False),
        ("x_params", False),
        ("__init", True),
    ],
)
def test_the_reserved_suffix_is_two_underscores_and_an_ascii_word(
    name: str, *, reserved: bool
) -> None:
    """Only the end after the last ``__`` counts, and only ASCII letters and digits."""
    assert (RESERVED_SUFFIX.search(name) is not None) is reserved


@pytest.mark.parametrize(
    ("name", "suggestion"),
    [("x__params", "x_params"), ("x___a", "x_a"), ("__a", "_a"), ("plain", "plain")],
)
def test_the_suggestion_is_never_reserved(name: str, suggestion: str) -> None:
    """The proposed name keeps the word and writes the underscores before it as one."""
    assert unreserved_name(name) == suggestion
    assert RESERVED_SUFFIX.search(suggestion) is None


def test_the_refusal_has_code_name_reserved() -> None:
    """A `ValidationError` (422) with its own code, and a sentence that says what to do."""
    with pytest.raises(NameReservedError) as refused:
        refuse_reserved_suffix("orders__params", what="Table name")

    assert isinstance(refused.value, ValidationError)
    assert refused.value.code == "name_reserved"
    assert str(refused.value) == (
        "Table name `orders__params` ends in two underscores and a word, which Lakana keeps for "
        "its own tables (such as a model's `__params`); choose another name, for example "
        "`orders_params`."
    )


def test_check_new_table_name_applies_the_older_rules_first() -> None:
    """A name both rules refuse is told the older reason."""
    with pytest.raises(ValidationError, match="must not contain '%'") as refused:
        check_new_table_name("a%__b")
    assert not isinstance(refused.value, NameReservedError)


def test_a_user_cannot_create_x__params(catalog: CatalogService, principal: PrincipalRef) -> None:
    """The name of a model's tracking table is refused for a table a person creates."""
    with pytest.raises(NameReservedError, match="Table name `x__params` ends in two"):
        catalog.create_table(principal, _ref("gold.x__params"), schema=_schema())


def test_names_with_double_underscores_inside_stay_valid(
    catalog: CatalogService, principal: PrincipalRef
) -> None:
    """``a__b_c`` and a namespace component ``x__a`` are not reserved."""
    catalog.create_table(principal, _ref("gold.a__b_c"), schema=_schema())
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["gold", "x__a"]))
    catalog.create_table(principal, _ref("gold.x__a.t"), schema=_schema())

    assert catalog.load_table(principal, _ref("gold.a__b_c")).ref.name == "a__b_c"


def test_every_way_of_creating_a_table_name_refuses_a_reserved_one(
    catalog: CatalogService, principal: PrincipalRef
) -> None:
    """A table, a written table, an external table and a view."""
    attempts = [
        lambda: catalog.create_table(principal, _ref("gold.n__v2"), schema=_schema()),
        lambda: _write(catalog, principal, "gold.n__v2", WriteMode.CREATE, pa.table({"id": [1]})),
        lambda: catalog.create_external_table(
            principal, _ref("bronze.n__v2"), location_pattern="raw/x/*.csv", format="csv"
        ),
        lambda: catalog.create_or_replace_view(
            principal, _ref("gold.n__v2"), sql="SELECT 1 AS id", references=[], columns=[]
        ),
    ]
    for attempt in attempts:
        with pytest.raises(NameReservedError, match="`n__v2` ends in two underscores"):
            attempt()


def test_rename_to_a_reserved_name_is_refused(
    catalog: CatalogService, principal: PrincipalRef
) -> None:
    """A table and a view keep their names."""
    catalog.create_table(principal, _ref("gold.orders"), schema=_schema())
    catalog.create_or_replace_view(
        principal, _ref("gold.v"), sql="SELECT 1 AS id", references=[], columns=[]
    )

    with pytest.raises(NameReservedError, match="`orders__old` ends in two underscores"):
        catalog.rename_table(principal, _ref("gold.orders"), _ref("gold.orders__old"))
    with pytest.raises(NameReservedError, match="`v__old` ends in two underscores"):
        catalog.rename_in_place(principal, _ref("gold.v"), "v__old")
    assert catalog.load_table(principal, _ref("gold.orders")).ref.name == "orders"


def test_undrop_under_a_reserved_name_is_refused(
    catalog: CatalogService, principal: PrincipalRef
) -> None:
    """``--as`` names a new name; the dropped table stays restorable under another one."""
    catalog.create_table(principal, _ref("gold.orders"), schema=_schema())
    catalog.drop_table(principal, _ref("gold.orders"))

    with pytest.raises(NameReservedError, match="`orders__v1` ends in two underscores"):
        catalog.undrop_table(principal, _ref("gold.orders"), new_name="orders__v1")
    assert catalog.undrop_table(principal, _ref("gold.orders")).ref.name == "orders"


def test_an_artifact_cannot_take_a_reserved_name(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """An artifact is listed among a namespace's tables, so its new name meets the rule."""
    service = artifact_service(session, tmp_path)
    reserved = dataclasses.replace(ARTIFACT_REF, name="churn__v2")

    with pytest.raises(NameReservedError, match="Artifact name `churn__v2` ends in two"):
        service.begin_upload(principal, reserved, artifact_document({"m": b"weights"}))
    assert session.query(Table).filter(Table.name == reserved.name).count() == 0


def test_a_stored_artifact_with_a_reserved_name_takes_a_new_version(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """Only a new artifact name is refused."""
    service = artifact_service(session, tmp_path)
    service.begin_upload(principal, ARTIFACT_REF, artifact_document({"m": b"weights"}))
    session.commit()
    stored = dataclasses.replace(ARTIFACT_REF, name="churn__v2")
    session.execute(update(Table).where(Table.name == "churn").values(name=stored.name))
    session.commit()

    assert service.begin_upload(principal, stored, artifact_document({"m": b"w2"})).upload_id


def test_an_existing_reserved_name_stays_usable(
    session: Session, catalog: CatalogService, principal: PrincipalRef
) -> None:
    """Read, listed, written, renamed away, dropped and restored under its own name."""
    _stored(session, catalog, principal, "orders__old")
    ref = _ref("gold.orders__old")

    assert catalog.load_table(principal, ref).ref == ref
    assert ref in catalog.list_tables(principal, "dev", NamespacePath.from_parts(["gold"]))
    _write(catalog, principal, ref.dotted(), WriteMode.APPEND, pa.table({"id": [1]}))
    catalog.drop_table(principal, ref)
    assert catalog.undrop_table(principal, ref).ref == ref
    renamed = catalog.rename_table(principal, ref, _ref("gold.orders_old"))
    assert renamed.ref.name == "orders_old"
    catalog.drop_table(principal, renamed.ref)


def test_a_dropped_reserved_name_may_be_created_again(
    session: Session, catalog: CatalogService, principal: PrincipalRef
) -> None:
    """A rebuild re-creates a table under the name its tombstone holds: not a new name."""
    _stored(session, catalog, principal, "orders__old")
    catalog.drop_table(principal, _ref("gold.orders__old"))

    created = catalog.create_table(principal, _ref("gold.orders__old"), schema=_schema())

    assert created.ref.name == "orders__old"


def test_the_server_warns_about_existing_reserved_names(
    session: Session, catalog: CatalogService, principal: PrincipalRef
) -> None:
    """One warning: the count, the deadline and the command that renames each name."""
    assert reserved_names_warning(session) is None
    catalog.create_table(principal, _ref("gold.a__b_c"), schema=_schema())
    _stored(session, catalog, principal, "orders__old")
    catalog.create_table(principal, _ref("gold.plain"), schema=_schema())
    session.execute(update(Table).where(Table.name == "plain").values(name="o'k__v2"))
    session.commit()

    assert [(found.environment, found.dotted()) for found in find_reserved_names(session)] == [
        ("dev", "gold.o'k__v2"),
        ("dev", "gold.orders__old"),
    ]
    assert reserved_names_warning(session) == (
        "2 table, view or artifact name(s) end in two underscores and a word, which Lakana keeps "
        "for its own tables. They still work; a new name like them is refused since 2026-12-09, "
        "and these are refused from 1.0.0. Rename each table or view; a rename keeps grants, row "
        "filters, column masks and history.\n"
        "- dev: gold.o'k__v2: lakana table rename --parts gold 'o'\"'\"'k__v2' --to "
        "'o'\"'\"'k_v2' --env dev\n"
        "- dev: gold.orders__old: lakana table rename --parts gold orders__old --to orders_old "
        "--env dev"
    )


def test_the_warning_tells_an_artifact_to_be_stored_anew_and_dropped(
    session: Session, tmp_path: Path, principal: PrincipalRef
) -> None:
    """An artifact cannot be renamed, so its line gives the steps that work."""
    service = artifact_service(session, tmp_path)
    service.begin_upload(principal, ARTIFACT_REF, artifact_document({"m": b"weights"}))
    session.commit()
    session.execute(update(Table).where(Table.name == "churn").values(name="churn__v2"))
    session.commit()

    warning = reserved_names_warning(session)

    assert warning is not None
    assert warning.endswith(
        "- dev: models.churn__v2: an artifact cannot be renamed: store it under a new name, such "
        "as churn_v2 (rename its asset in git and run it, or `lakana artifact upload`), then "
        "drop it: lakana artifact delete models.churn__v2 --env dev"
    )


def test_a_name_no_tombstone_holds_was_no_tracking_table(
    session: Session, catalog: CatalogService, principal: PrincipalRef
) -> None:
    """Only the newest tombstone of the exact name is read; another name's is passed over."""
    catalog.create_table(principal, _ref("gold.other"), schema=_schema())
    catalog.drop_table(principal, _ref("gold.other"))
    env = session.scalars(select(Environment).where(Environment.name == "dev")).one()
    gold = NamespacePath.from_parts(["gold"])

    assert dropped_row(session, env.id, gold, "orders__old") is None
    assert catalog._dropped_tracking_table(env, _ref("gold.orders__old")) is False
