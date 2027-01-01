"""Tests for the limits within which Lakana's writes follow a table's properties."""

import subprocess
import sys
from pathlib import Path

import pytest
from pyiceberg.partitioning import UNPARTITIONED_PARTITION_SPEC
from pyiceberg.schema import Schema
from pyiceberg.table import TableProperties
from pyiceberg.table.metadata import TableMetadata, new_table_metadata
from pyiceberg.table.sorting import UNSORTED_SORT_ORDER
from pyiceberg.types import LongType, NestedField

from lakana_core.catalog.write_limits import LIMITS, for_writing
from lakana_core.errors import ValidationError

KIB, MIB = 1024, 1024**2
CODEC, LEVEL = TableProperties.PARQUET_COMPRESSION, TableProperties.PARQUET_COMPRESSION_LEVEL
HUGE = str(10**30)


def _metadata(properties: dict[str, str]) -> TableMetadata:
    """Make the metadata of a table with these properties.

    Parameters
    ----------
    properties
        The properties.

    Returns
    -------
    TableMetadata
        The metadata.
    """
    return new_table_metadata(
        schema=Schema(NestedField(1, "id", LongType(), required=False)),
        partition_spec=UNPARTITIONED_PARTITION_SPEC,
        sort_order=UNSORTED_SORT_ORDER,
        location="file:///nowhere",
        properties=properties,
    )


def test_every_kind_of_write_ends_whatever_number_a_property_holds(
    catalog_template: Path, tmp_path: Path
) -> None:
    child = Path(__file__).with_name("write_limits_child.py")
    try:
        result = subprocess.run(
            [sys.executable, str(child), str(catalog_template), str(tmp_path)],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        cases = (exc.stdout or b"").decode().splitlines()
        pytest.fail(f"This write did not end: {cases[-1:]}")
    assert result.returncode == 0, result.stdout[-200:] + result.stderr[-2000:]
    assert result.stdout.splitlines()[-1] == "done"


@pytest.mark.parametrize(
    ("name", "default", "least", "most"),
    [
        ("write.parquet.row-group-limit", 1_048_576, 10_000, 1_048_576),
        ("write.parquet.page-row-limit", 20_000, 1_000, 1_048_576),
        ("write.parquet.page-size-bytes", MIB, 64 * KIB, 16 * MIB),
        ("write.parquet.dict-size-bytes", 2 * MIB, 64 * KIB, 16 * MIB),
        ("write.target-file-size-bytes", 512 * MIB, 4 * MIB, 512 * MIB),
        ("commit.manifest.target-size-bytes", 8 * MIB, 64 * KIB, 32 * MIB),
        ("commit.manifest.min-count-to-merge", 100, 2, 10_000),
        ("write.summary.partition-limit", 0, 1, 100),
    ],
)
def test_a_number_counts_as_the_nearest_limit_or_the_default(
    name: str, default: int, least: int, most: int
) -> None:
    between = (least + most) // 2
    cases = {"0": default, "-1": default, "1": least, str(between): between, HUGE: most}
    for stated, used in cases.items():
        metadata = _metadata({name: stated, "owner": "me"})
        properties = for_writing(metadata).properties
        assert (properties[name], properties["owner"]) == (str(used), "me")
        assert metadata.properties[name] == stated


@pytest.mark.parametrize(
    ("codec", "stated", "used"),
    [
        (None, "-1", "-1"),
        (None, "0", "0"),
        (None, "22", "12"),
        ("ZSTD", HUGE, "12"),
        ("gzip", "0", "1"),
        ("gzip", "-1", "1"),
        ("gzip", HUGE, "9"),
        ("brotli", "-1", "0"),
        ("brotli", "11", "9"),
        ("lz4", "12", "9"),
        ("snappy", "3", None),
        ("uncompressed", "3", None),
    ],
)
def test_a_compression_level_stays_within_what_its_codec_allows(
    codec: str | None, stated: str, used: str | None
) -> None:
    properties = {LEVEL: stated} if codec is None else {LEVEL: stated, CODEC: codec}
    assert for_writing(_metadata(properties)).properties.get(LEVEL) == used


def test_a_blank_number_counts_as_not_set() -> None:
    blank = dict.fromkeys([*LIMITS, LEVEL, TableProperties.WRITE_TARGET_FILE_SIZE_BYTES], "")
    assert for_writing(_metadata(blank)).properties == for_writing(_metadata({})).properties


def test_properties_that_are_not_set_stay_so_except_for_the_size_of_a_file() -> None:
    assert for_writing(_metadata({})).properties == {"write.target-file-size-bytes": str(512 * MIB)}


@pytest.mark.parametrize(
    "name", [LEVEL, "write.parquet.page-row-limit", "write.target-file-size-bytes"]
)
@pytest.mark.parametrize("stated", ["many", "1.5", "9" * 5_000])
def test_a_property_that_is_not_a_number_is_named_without_its_value(name: str, stated: str) -> None:
    with pytest.raises(ValidationError) as refused:
        for_writing(_metadata({name: stated}))
    assert name in str(refused.value)
    assert stated not in str(refused.value)
