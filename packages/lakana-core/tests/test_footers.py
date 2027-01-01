"""What a Parquet footer says about nested fields, and what reading many of them may take."""

from __future__ import annotations

import io
import itertools
import random
import threading
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from pyiceberg.io.pyarrow import PyArrowFileIO
from pyiceberg.schema import make_compatible_name

from lakana_core.catalog import footers
from lakana_core.catalog.footers import (
    FooterBudget,
    FootersTooLarge,
    LayoutNotKnown,
    LayoutTooLarge,
    NotParquet,
    any_moved,
    conflict,
    layout_from,
    nested_in_file,
    written_form,
)


def _field(name: str, inside: list[pa.Field] | None, field_id: int) -> pa.Field:
    """Build a field of a data file.

    Parameters
    ----------
    name
        Its name.
    inside
        The fields of its struct; `None` for a number.
    field_id
        Its id.

    Returns
    -------
    pa.Field
        The field.
    """
    kind = pa.int64() if inside is None else pa.struct(inside)
    return pa.field(name, kind, metadata={"PARQUET:field_id": str(field_id)})


@pytest.mark.parametrize("columns", [1, 13, 14, 15, 200])
def test_the_schema_elements_are_counted_before_a_footer_is_parsed(columns: int) -> None:
    file = io.BytesIO()
    fields = [pa.field(f"c{number}", pa.int64()) for number in range(columns)]
    pq.write_table(pa.schema(fields).empty_table(), file)
    content = file.getvalue()
    footer = content[-8 - int.from_bytes(content[-8:-4], "little") : -8]
    assert footers._schema_elements(footer) == columns + 1


@pytest.mark.parametrize(
    "footer", [b"", b"\x15", b"\x15\x04\x19", b"\x15\x04\x19\xfc\xff", b"x" * 9]
)
def test_a_footer_that_does_not_begin_like_one_is_refused(footer: bytes) -> None:
    with pytest.raises(NotParquet):
        footers._schema_elements(footer)


def test_a_layout_names_each_field_once_however_deep_it_lies() -> None:
    """A path for each field would repeat the long name a thousand times."""
    many = [_field(f"f{number}", None, number) for number in range(10, 1_010)]
    column = _field("c", [_field("n" * 1_000, [_field("m" * 1_000, many, 3)], 2)], 1)
    nested, complete = nested_in_file(pa.schema([column]))
    assert complete
    layout = layout_from(nested)
    assert len(layout) == 1_002
    assert sum(len(name) for _, name in layout.values()) < 10_000


def test_a_field_id_used_twice_is_refused_wherever_it_is() -> None:
    inside = _field("a", None, 2)
    with pytest.raises(LayoutNotKnown):
        nested_in_file(pa.schema([_field("c", [inside, _field("b", None, 2)], 1)]))
    with pytest.raises(LayoutNotKnown):
        nested_in_file(pa.schema([_field("c", [inside], 1), _field("d", None, 2)]))


def test_flat_columns_do_not_count_as_nested_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    flat = [_field(f"c{number}", None, number) for number in range(10, 20)]
    monkeypatch.setattr(footers, "MAX_NESTED_FIELDS", 1)
    nested, _ = nested_in_file(pa.schema([*flat, _field("c", [_field("a", None, 2)], 1)]))
    assert len(nested) == 1
    with pytest.raises(LayoutTooLarge):
        nested_in_file(pa.schema([_field("c", [_field("a", None, 2), _field("b", None, 3)], 1)]))


def test_a_flat_table_may_be_wider_than_nested_columns_may(tmp_path: Path) -> None:
    columns = footers.MAX_NESTED_FIELDS + 1
    path = tmp_path / "wide.parquet"
    with pq.ParquetWriter(path, pa.schema([(f"{n:x}", pa.int8()) for n in range(columns)])):
        pass
    assert footers.read_footer(PyArrowFileIO(), path.as_uri(), FooterBudget(), len) == columns


def test_the_limits_on_names_depth_and_number() -> None:
    field, number = _field("n" * footers.MAX_NAME_LENGTH, None, 1), 1
    for number in range(2, footers.MAX_DEPTH + 2):
        field = _field("s", [field], number)
    nested, _ = nested_in_file(pa.schema([field]))
    assert len(nested) == footers.MAX_DEPTH
    with pytest.raises(LayoutTooLarge):
        nested_in_file(pa.schema([_field("s", [field], number + 1)]))
    with pytest.raises(LayoutTooLarge):
        nested_in_file(pa.schema([_field("c", [_field("n" * 1_001, None, 2)], 1)]))


def test_a_field_in_the_place_of_another_is_a_conflict_and_a_shared_place_is_not() -> None:
    now = {3: (2, "city"), 4: (2, "CITY")}
    assert conflict(now, now) is None
    assert conflict(now, {3: (2, "City")}) is None
    assert conflict(now, {3: (2, "City")}, key=str) == 3
    assert conflict(now, {9: (2, "city")}) is not None
    assert conflict(now, {3: (8, "city")}) == 3
    assert conflict({3: (2, "\u00c4")}, {3: (2, "\u00e4")}) == 3


def test_a_field_that_moved_between_two_schemas_is_noticed() -> None:
    first = {3: (2, "city"), 4: (2, "country")}
    assert not any_moved([first, {**first, 5: (2, "zip")}, {4: (2, "country")}])
    assert any_moved([first, {3: (2, "town")}])
    assert any_moved([first, {5: (2, "city")}])


def test_footers_are_parsed_at_the_same_time_only_up_to_a_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(footers, "MAX_PARSED_BYTES", 10)
    budget, order = FooterBudget(), []
    asked, small = threading.Event(), threading.Event()

    def large() -> None:
        asked.set()
        with budget.reading(20):  # Larger than the limit: it gets its turn alone.
            order.append("large")

    with budget.reading(5):
        waiting = threading.Thread(target=large)
        waiting.start()
        assert asked.wait(timeout=20)
        with budget.reading(5):
            small.set()
        order.append("small")
    waiting.join(timeout=20)
    assert order == ["small", "large"]


def test_a_thread_that_waits_for_its_turn_ends_with_the_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(footers, "MAX_PARSED_BYTES", 10)
    budget, refused = FooterBudget(), threading.Event()

    def later() -> None:
        with pytest.raises(FootersTooLarge), budget.reading(10):
            pass
        refused.set()

    with budget.reading(10):
        waiting = threading.Thread(target=later)
        waiting.start()
        budget.close()
        assert refused.wait(timeout=20)
    waiting.join(timeout=20)


def test_footers_that_are_too_large_together_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(footers, "MAX_FOOTERS_BYTES", 10)
    budget = FooterBudget()
    with budget.reading(10):
        pass
    with pytest.raises(FootersTooLarge), budget.reading(1):
        pass


def _as_java_writes(name: str) -> str:
    """Replace what Iceberg's Java library replaces, as `AvroSchemaUtil.makeCompatibleName` does.

    Parameters
    ----------
    name
        A name in a table.

    Returns
    -------
    str
        The name in a data file.
    """
    content, parts = name.encode("utf-16-be"), []
    for at in range(0, len(content), 2):
        unit = chr(int.from_bytes(content[at : at + 2]))
        kind = unicodedata.category(unit)
        if unit == "_" or kind[0] == "L" or (kind == "Nd" and at):
            parts.append(unit)
        else:
            parts.append(f"_{unit}" if kind == "Nd" else f"_x{ord(unit):X}")
    return "".join(parts)


@pytest.mark.parametrize(
    ("name", "java", "pyiceberg"),
    [
        ("my-city", "my_x2Dcity", "my_x2Dcity"),
        ("co\u2082", "co_x2082", "co\u2082"),
        ("\u00bd", "_xBD", "_xBD"),
        ("a\u00bd", "a_xBD", "a\u00bd"),
        ("\u00b2a", "_xB2a", "_\u00b2a"),
        ("part_\u2167", "part__x2167", "part_\u2167"),
        ("a\U0001f600", "a_xD83D_xDE00", "a_x1F600"),
        ("a\U00020000b", "a_xD840_xDC00b", "a\U00020000b"),
        ("\U0001d7cf", "_xD835_xDFCF", "_\U0001d7cf"),
        ("1st", "_1st", "_1st"),
    ],
)
def test_the_spellings_of_a_special_name_have_one_form(
    name: str, java: str, pyiceberg: str
) -> None:
    """The names Java gives were made with the Java library's own rule (Java 25)."""
    assert (_as_java_writes(name), make_compatible_name(name)) == (java, pyiceberg)
    assert written_form(name) == written_form(java) == written_form(pyiceberg) != name


@pytest.mark.parametrize(
    "name",
    [
        "city",
        "_1",
        "gr\u00f6\u00dfe",
        "\u00e4",
        "caf\u00e9",
        "\u6771\u4eac",
        "\u0433\u043e\u0434",
        "a\u0663",
    ],
)
def test_a_name_of_ordinary_letters_and_digits_is_not_special(name: str) -> None:
    assert written_form(name) == name == _as_java_writes(name) == make_compatible_name(name)


@pytest.mark.parametrize("letter", ["\u1e9e", "\u1c8a", "\ua7ff", "\u0378"])
def test_a_letter_that_only_some_writers_know_can_be_kept_or_replaced(letter: str) -> None:
    """From Unicode 5.1, 16 and 7, and a place that is still free."""
    kept, replaced = f"a{letter}", f"a_x{ord(letter):X}"
    assert written_form(kept) == written_form(replaced) == replaced


def test_two_names_have_one_form_only_if_one_of_them_is_special() -> None:
    """Such a table is read by the names in its files, so no field can stand for another."""
    draw = random.Random(1)
    parts = [
        *"_x2DB-A1\u00b2\u2082\u00bd\u00e4\u0663\u1e9e\U0001f600\U0001d7cf",
        "_x",
        "_xD83D",
        "_xDE00",
        "__x",
    ]
    forms: dict[str, str] = {}
    for _ in range(20_000):
        name = "".join(draw.choices(parts, k=draw.randrange(1, 5)))
        form = written_form(name)
        for spelling in (_as_java_writes(name), make_compatible_name(name), form):
            assert written_form(spelling) == form, name
            assert spelling == name or form != name, name
        if form == name:
            assert forms.setdefault(form, name) == name


def test_names_that_are_one_to_duckdb_have_one_form() -> None:
    """DuckDB does not tell A to Z from a to z, so neither may what comes after a replacement."""
    parts = ["_", "_x", "_X", "B2", "b2", "D83D", "d83d", "_xDE00", "_xde00", "a", "1"]
    parts += ["\u00b2", "\U0001f600", "\u2082"]
    forms: dict[str, str] = {}
    for length in range(1, 5):
        for one in itertools.product(parts, repeat=length):
            name = "".join(one)
            form = footers.folded(written_form(name))
            assert forms.setdefault(footers.folded(name), form) == form, name


def _file(*names: str) -> bytes:
    """Write a Parquet file without rows.

    Parameters
    ----------
    *names
        Its columns.

    Returns
    -------
    bytes
        The file.
    """
    file = io.BytesIO()
    pq.write_table(pa.schema([pa.field(name, pa.int64()) for name in names]).empty_table(), file)
    return file.getvalue()


@pytest.mark.parametrize("columns", [50, 2], ids=["large", "long_comparison"])
def test_a_small_footer_does_not_wait_for_what_takes_long(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, columns: int
) -> None:
    small, large = tmp_path / "small.parquet", tmp_path / "large.parquet"
    small.write_bytes(_file("a"))
    large.write_bytes(_file(*(f"column_{number}" for number in range(columns))))
    monkeypatch.setattr(footers, "SMALL_FOOTER_BYTES", 1_000)
    given_back = mock.Mock()
    monkeypatch.setattr(footers, "trim_freed", given_back)
    begun, end = threading.Event(), threading.Event()

    def wait(schema: pa.Schema) -> int:
        """Occupy the thread that parses.

        Parameters
        ----------
        schema
            The schema.

        Returns
        -------
        int
            The number of columns.
        """
        begun.set()
        end.wait(timeout=20)
        return len(schema)

    def read(path: Path, look: Callable[[pa.Schema], int], *, long: bool = False) -> int:
        """Read a footer as a commit of its own does.

        Parameters
        ----------
        path
            The file.
        look
            What to do with the schema.
        long
            Whether that takes long.

        Returns
        -------
        int
            What `look` says.
        """
        return footers.read_footer(PyArrowFileIO(), path.as_uri(), FooterBudget(), look, long=long)

    with ThreadPoolExecutor(2) as pool:
        slow = pool.submit(read, large, wait, long=columns < 50)
        try:
            assert begun.wait(timeout=20)
            assert pool.submit(read, small, len).result(timeout=5) == 1
            assert not slow.done()
            given_back.assert_not_called()
        finally:
            end.set()
        assert slow.result(timeout=20) == columns
        given_back.assert_called_once_with()
