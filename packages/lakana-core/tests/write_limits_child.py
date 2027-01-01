"""Write with every limited table property at the ends of its range, in a process of its own.

Started by `test_write_limits.py`, which gives it a time limit: a write that does not end can be
ended only together with its process. Every case is printed before it starts.
"""

import sys
import uuid
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from core_test_helpers import _prepared_catalog, copied_catalog
from pyiceberg.io.pyarrow import PyArrowFileIO
from pyiceberg.schema import Schema
from pyiceberg.table import TableProperties
from pyiceberg.table.update import SetPropertiesUpdate
from pyiceberg.types import LongType, NestedField
from sqlalchemy.orm import Session

from lakana_core.auth import AllowAllAuthorization, PrincipalRef
from lakana_core.catalog.write_limits import LIMITS
from lakana_core.catalog.writes import live_data_files
from lakana_core.config import DatabaseConfig
from lakana_core.db import create_engine
from lakana_core.identifiers import NamespacePath, TableRef
from lakana_core.models import Principal, PrincipalType

PROPERTIES = (
    *LIMITS,
    TableProperties.PARQUET_COMPRESSION_LEVEL,
    TableProperties.WRITE_TARGET_FILE_SIZE_BYTES,
)
VALUES = ("", "0", "-1", "1", str(10**30))
ROWS = 3


def main(template: Path, directory: Path) -> None:
    """Run every case and check what it wrote.

    Parameters
    ----------
    template
        A database with the schema created.
    directory
        Where the database and the tables go.
    """
    engine = create_engine(DatabaseConfig(url=copied_catalog(template, directory / "db")))
    with Session(engine) as session:
        who = PrincipalRef(id=uuid.uuid4(), name="admin", type=PrincipalType.USER)
        session.add(Principal(id=who.id, type=who.type, name=who.name, is_active=True))
        session.commit()
        silver = NamespacePath.parse("silver")
        catalog = _prepared_catalog(session, directory, AllowAllAuthorization())
        for how in ("append", "replace", "merge", "history"):
            ref = TableRef(environment="dev", namespace=silver, name=how)
            options = {"key": ["id"]} if how in ("merge", "history") else {}
            write = getattr(catalog, how)
            seen: set[str] = set()
            if how == "history":
                first = pa.table({"id": pa.array([0], pa.int64())})
                write(who, ref, first, **options, expected_snapshot_id="none")
                metadata = catalog.load_table(who, ref).metadata
                seen = {file.file_path for file in live_data_files(metadata, PyArrowFileIO())}
            else:
                schema = Schema(NestedField(1, "id", LongType(), required=False))
                catalog.create_table(who, ref, schema=schema)
            for number, value in enumerate(VALUES):
                print(how, value, flush=True)
                # Merging lets appends join manifests, which two of the properties are about.
                stated = {name: value for name in PROPERTIES}
                stated[TableProperties.MANIFEST_MERGE_ENABLED] = "true"
                change = SetPropertiesUpdate(updates=stated)
                catalog.commit_table(who, ref, requirements=[], updates=[change])
                start = 1 + number * ROWS
                rows = pa.table({"id": pa.array(range(start, start + ROWS), pa.int64())})
                write(who, ref, rows, **options)
                metadata = catalog.load_table(who, ref).metadata
                assert stated.items() <= metadata.properties.items()
                files = {
                    file.file_path: file.record_count
                    for file in live_data_files(metadata, PyArrowFileIO())
                }
                new = files.keys() - seen
                assert sum(files[path] for path in new) == ROWS
                for path in new:
                    assert pq.read_metadata(path.removeprefix("file://")).num_row_groups == 1
                seen |= files.keys()
    engine.dispose()
    print("done", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
