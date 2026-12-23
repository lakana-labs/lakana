"""Tests for raw-zone external table registration."""

import os
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from core_test_helpers import _config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from lakana_core.auth import PrincipalRef
from lakana_core.catalog import schema_inference
from lakana_core.catalog.service import MAX_STORED_COLUMNS_BYTES, CatalogService
from lakana_core.errors import AlreadyExistsError, ConflictError, NotFoundError, ValidationError
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import TableType
from lakana_core.storage.fsspec_storage import FsspecStorage


def test_create_external_table_infers_schema_from_a_sample_file(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """Registering a raw-zone table reads a sample file's schema, not a caller-declared one."""
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    (tmp_path / "raw" / "events").mkdir(parents=True)
    pq.write_table(
        pa.table({"id": [1, 2], "name": ["a", "b"]}),
        tmp_path / "raw" / "events" / "part-0.parquet",
    )
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="events")

    table = catalog.create_external_table(
        principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
    )

    assert table.table_type == TableType.EXTERNAL
    assert table.external_config is not None
    assert table.external_config["location_pattern"] == "raw/events/*.parquet"
    assert table.external_config["format"] == "parquet"
    assert set(table.external_config["schema"]) == {"id", "name"}


def _raw(catalog: CatalogService, principal: PrincipalRef, tmp_path: Path) -> tuple[TableRef, Path]:
    """Make `dev` with an empty directory `raw/events`.

    Parameters
    ----------
    catalog
        The catalog.
    principal
        The acting principal.
    tmp_path
        The storage root.

    Returns
    -------
    tuple of (TableRef, Path)
        The table to register and the directory of its files.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    files = tmp_path / "raw" / "events"
    files.mkdir(parents=True)
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="events")
    return ref, files


@pytest.mark.parametrize("columns", [2, 2_000], ids=["small footer", "footer past the first read"])
def test_a_parquet_sample_is_read_from_its_footer_only(
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    columns: int,
) -> None:
    """A large Parquet file registers whatever its size: its rows are never read."""
    ref, files = _raw(catalog, principal, tmp_path)
    rows = os.urandom(300_000)
    pq.write_table(
        pa.table({"rows": [rows], **{f"c{n}": [n] for n in range(columns)}}), files / "a.parquet"
    )
    monkeypatch.setattr(schema_inference, "MAX_SAMPLE_BYTES", 1_000)
    read: list[int] = []
    read_end = FsspecStorage.read_end

    def counting(self: FsspecStorage, path: str, count: int) -> bytes:
        """Note how much is read.

        Parameters
        ----------
        self
            The storage.
        path
            The file.
        count
            The bytes asked for.

        Returns
        -------
        bytes
            The end of the file.
        """
        end = read_end(self, path, count)
        read.append(len(end))
        return end

    monkeypatch.setattr(FsspecStorage, "read_end", counting)
    table = catalog.create_external_table(
        principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
    )
    assert table.external_config is not None
    assert len(table.external_config["schema"]) == columns + 1
    assert sum(read) < (files / "a.parquet").stat().st_size - len(rows) + 2 * 64 * 1024


def test_a_parquet_footer_past_its_limit_is_refused(
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref, files = _raw(catalog, principal, tmp_path)
    pq.write_table(pa.table({f"c{n}": [n] for n in range(2_000)}), files / "a.parquet")
    monkeypatch.setattr(schema_inference, "MAX_FOOTER_BYTES", 1_000)
    with pytest.raises(
        ValidationError, match=r"footer of 'raw/events/a\.parquet'.*at most 0\.0 MiB"
    ):
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
        )


@pytest.mark.parametrize(
    ("file_format", "content", "columns"),
    [
        ("csv", b"n,t\n" + b"1234,a\n" * 600_000 + b"x,a\n", ["n", "t"]),
        ("json", b'{"n": 1}\n' * 100 + b'{"n": 1, "late": 2}\n', ["n"]),
    ],
    ids=["csv", "json"],
)
def test_the_columns_of_a_large_csv_or_json_file_come_from_its_start(
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_format: str,
    content: bytes,
    columns: list[str],
) -> None:
    """Past the limit no more is read: a later column or type is not in the schema."""
    ref, files = _raw(catalog, principal, tmp_path)
    (files / f"a.{file_format}").write_bytes(content)
    assert len(content) > schema_inference.CSV_SAMPLE_BYTES or file_format == "json"
    monkeypatch.setattr(schema_inference, "MAX_SAMPLE_BYTES", 205)  # inside a line
    with mock.patch.object(FsspecStorage, "read", side_effect=AssertionError("read whole")):
        table = catalog.create_external_table(
            principal, ref, location_pattern=f"raw/events/*.{file_format}", format=file_format
        )
    assert table.external_config
    schema = table.external_config["schema"]
    assert list(schema) == columns
    assert schema["n"] == "int64"


def test_a_large_json_file_without_a_line_end_in_its_start_is_refused(
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref, files = _raw(catalog, principal, tmp_path)
    (files / "a.json").write_bytes(b'{"n": "' + b"x" * 1_000 + b'"}\n')
    monkeypatch.setattr(schema_inference, "MAX_SAMPLE_BYTES", 900)
    with pytest.raises(ValidationError) as refused:
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events/*.json", format="json"
        )
    assert str(refused.value) == (
        "'raw/events/a.json' has no line end in its first 0.0 MiB, which Lakana reads to find the "
        "table's columns. Write one JSON object on each line."
    )


def test_an_external_table_whose_columns_take_too_much_is_refused(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """The column names come from the caller's file; nothing is stored, so the name stays free."""
    ref, files = _raw(catalog, principal, tmp_path)
    lines = [
        b'{"%s%d": 1}\n' % (b"x" * 10_000, n) for n in range(MAX_STORED_COLUMNS_BYTES // 10_000 + 1)
    ]
    (files / "a.json").write_bytes(b"".join(lines))
    with pytest.raises(ValidationError, match="take more than 1,048,576 bytes"):
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events/*.json", format="json"
        )
    (files / "a.json").write_bytes(b'{"n": 1}\n')
    catalog.create_external_table(
        principal, ref, location_pattern="raw/events/*.json", format="json"
    )


@pytest.mark.parametrize(
    ("file_format", "content"),
    [
        ("csv", b"a\nprivate,private\n"),
        ("csv", "private,Größe\n1,2\n".encode("latin-1")),
        ("json", b"private"),
        ("json", '{"privateß": 1}\n'.encode("latin-1")),
        ("parquet", b"private" * 10),
    ],
    ids=["csv", "csv-latin-1", "json", "json-latin-1", "parquet"],
)
def test_a_file_that_is_not_of_the_format_is_refused_without_quoting_it(
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
    file_format: str,
    content: bytes,
) -> None:
    """The caller's mistake is a refusal, not a server error, and shows nothing of the file."""
    ref, files = _raw(catalog, principal, tmp_path)
    (files / "a").write_bytes(content)
    with pytest.raises(ValidationError, match=f"cannot be read as {file_format}") as refused:
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events/*", format=file_format
        )
    assert "private" not in str(refused.value)


def test_create_external_table_is_not_restricted_to_the_medallion_namespaces(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """Raw is exempt from the naming rule create_table enforces on ICEBERG tables.

    The catalog *namespace* a table is registered under (``landing`` here,
    not one of `bronze`/`silver`/`gold`) is independent of the *storage*
    zone its `location_pattern` claims, which is always confined under
    `raw/`.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["landing"]))
    (tmp_path / "raw" / "landing").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "landing" / "a.parquet")
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["landing"]), name="a")

    table = catalog.create_external_table(
        principal, ref, location_pattern="raw/landing/*.parquet", format="parquet"
    )

    assert table.table_type == TableType.EXTERNAL


def test_create_external_table_confines_the_location_to_the_storage_root(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """A location pattern escaping the environment's storage root is refused."""
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="evil")

    with pytest.raises(ValidationError):
        catalog.create_external_table(
            principal, ref, location_pattern="../../etc/*.parquet", format="parquet"
        )


def test_create_external_table_raises_not_found_when_no_file_matches_the_pattern(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """A syntactically valid glob that matches no file is a 404, not an empty schema."""
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    (tmp_path / "raw" / "events").mkdir(parents=True)
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="events")

    with pytest.raises(NotFoundError):
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
        )


def test_create_external_table_raises_already_exists_for_a_duplicate_name(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """Registering the same name twice is refused by the ordinary pre-existence check.

    Unlike `test_create_external_table_race_on_the_unique_constraint_raises_already_exists`,
    which forces the race path by patching `_lookup_table` to miss an existing row,
    this exercises the direct check with no patching involved.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    (tmp_path / "raw" / "events").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "events" / "part-0.parquet")
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="events")
    catalog.create_external_table(
        principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
    )

    with pytest.raises(AlreadyExistsError):
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
        )


def test_create_external_table_over_another_tables_claim_does_no_storage_io(
    catalog: CatalogService, principal: PrincipalRef, session: Session, tmp_path: Path
) -> None:
    """A create over another table's claim is refused before any storage I/O.

    Before this fix, `create_external_table` listed the claimed directory
    and read a sample file from it *before* ever checking whether the
    claim was already taken — an existence oracle (a 404 "no file matches"
    versus a 422 "claim taken" tells an unprivileged caller whether a
    directory exists at all) and a cross-table read (the sample file read
    to infer schema would be another table's own data, read before the
    caller is ever confirmed to have a claim of their own). `check_claim_free`
    now runs, unlocked, before any storage access; a locked re-check still
    runs immediately before the insert. Spies on `FsspecStorage.list`/
    `.read` (rather than counting bytes on disk) to prove no I/O happens
    at all, not just that it happens to find nothing.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    (tmp_path / "raw" / "customers").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "customers" / "a.parquet")
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="customers")
    catalog.create_external_table(
        principal, ref, location_pattern="raw/customers/*.parquet", format="parquet"
    )
    other_ref = TableRef(
        environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="loot"
    )

    with (
        mock.patch.object(FsspecStorage, "list", side_effect=AssertionError("must not list")),
        mock.patch.object(FsspecStorage, "read", side_effect=AssertionError("must not read")),
        pytest.raises(ValidationError) as exc_info,
    ):
        catalog.create_external_table(
            principal, other_ref, location_pattern="raw/customers/*.parquet", format="parquet"
        )

    assert str(exc_info.value) == "That directory is already claimed by another table."
    assert "customers" not in str(exc_info.value)


def test_create_external_table_race_on_the_unique_constraint_raises_already_exists(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """A concurrent writer that wins the insert race is still refused.

    The pre-existence check only produces a good error message in the
    common case; the ``(namespace_id, name)`` unique constraint is what
    actually arbitrates a genuine race. A real concurrent writer cannot be
    exercised against a single in-process session, so the race is simulated
    by patching the pre-check to miss the row that is, in fact, already
    there, forcing the insert itself to hit the constraint. The second call
    claims a disjoint `raw/` directory (`events-retry`, not `events`) so
    `check_claim_free` never fires — the constraint under test
    here is the name's, not the claim's.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    (tmp_path / "raw" / "events").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "events" / "part-0.parquet")
    (tmp_path / "raw" / "events-retry").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "events-retry" / "part-0.parquet")
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="events")
    catalog.create_external_table(
        principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
    )

    with (
        mock.patch.object(CatalogService, "_lookup_table", return_value=None),
        pytest.raises(AlreadyExistsError),
    ):
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events-retry/*.parquet", format="parquet"
        )


def test_create_external_table_reports_conflict_when_the_integrity_error_is_not_a_name_collision(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """An `IntegrityError` that is not a name collision must not be misreported as one.

    Dropping the namespace from another session between the pre-check and
    the insert is reachable in production — `drop_namespace` permits
    dropping a namespace that is empty at that instant — and manifests as a
    foreign-key violation, not a unique-constraint violation. A handler
    that assumes every `IntegrityError` here means "this name is taken"
    would tell a caller (or a REST layer mapping this to 409) something
    false. This does not attempt to reproduce the exact foreign-key race;
    it proves the classifying logic itself, by making `commit` fail for an
    unrelated reason while no conflicting row actually exists.
    """
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    (tmp_path / "raw" / "events").mkdir(parents=True)
    pq.write_table(pa.table({"id": [1]}), tmp_path / "raw" / "events" / "part-0.parquet")
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="events")

    def _fail(self: Session) -> None:
        raise IntegrityError(
            "INSERT INTO tables (id, name) VALUES (?, ?)",
            {"id": "secret-uuid", "name": "events"},
            Exception("FOREIGN KEY constraint failed"),
        )

    with (
        mock.patch.object(Session, "commit", _fail),
        pytest.raises(ConflictError) as excinfo,
    ):
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
        )

    assert catalog.table_exists(principal, ref) is False
    # The statement and its bound parameters must not leak into the
    # message a caller (eventually a REST client) sees.
    assert "INSERT INTO" not in str(excinfo.value)
    assert "secret-uuid" not in str(excinfo.value)


def test_create_external_table_rejects_a_dotted_name(
    catalog: CatalogService, principal: PrincipalRef, tmp_path: Path
) -> None:
    """A dotted table name is refused for external tables too."""
    catalog.create_environment(principal, name="dev", storage=_config(tmp_path))
    catalog.create_namespace(principal, "dev", NamespacePath.from_parts(["raw"]))
    ref = TableRef(environment="dev", namespace=NamespacePath.from_parts(["raw"]), name="a.b")

    with pytest.raises(ValidationError, match=r"'a\.b'"):
        catalog.create_external_table(
            principal, ref, location_pattern="raw/events/*.parquet", format="parquet"
        )
