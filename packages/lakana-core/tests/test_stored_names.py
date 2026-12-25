"""The list of stored names: its form, what is written, and what a client may not write."""

import re
from pathlib import Path

import pyarrow as pa
import pytest

from lakana_core import stored_names
from lakana_core.auth import PrincipalRef
from lakana_core.catalog import attempt_stamp, files_read, history
from lakana_core.catalog.service import CatalogService
from lakana_core.config import StorageConfig
from lakana_core.identifiers import TableRef
from lakana_core.projects.asset_model import TRACKING_OF_PROPERTY
from lakana_core.stored_names import STORED_NAMES, StoredName, check_listed

SRC = Path(stored_names.__file__).parent


def test_every_stored_name_is_kebab_case_and_listed_once() -> None:
    names = [entry.name for entry in STORED_NAMES]
    assert all(re.fullmatch(r"lakana\.[a-z]+(-[a-z]+)*", name) for name in names)
    assert len(names) == len(set(names))


def test_the_code_takes_its_names_from_the_list() -> None:
    """A module that spells a listed name itself could drift from the list."""
    spelled = {name for entry in STORED_NAMES for name in (entry.name, *entry.also_read)}
    literals = [f"{quote}{name}{quote}".encode() for name in spelled for quote in "\"'"]
    copies = [
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if path.name != "stored_names.py"
        and b"lakana." in (text := path.read_bytes())
        and any(literal in text for literal in literals)
    ]
    assert copies == []
    assert {
        attempt_stamp.TASK_RUN_PROPERTY,
        attempt_stamp.CLAIM_PROPERTY,
        history.HISTORY_KEY_PROPERTY,
        TRACKING_OF_PROPERTY,
        files_read.FILES_READ_METADATA_KEY.decode(),
    } <= spelled


def test_a_name_that_is_not_listed_is_never_written() -> None:
    check_listed(["owner", "lakana.history-key"], "table property")
    with pytest.raises(RuntimeError, match=r"lakana\.invented is written as a table property"):
        check_listed(["lakana.invented"], "table property")
    with pytest.raises(RuntimeError, match=r"lakana\.history-key is written as a snapshot summary"):
        check_listed(["lakana.history-key"], "snapshot summary")


def test_a_commit_that_would_store_an_unlisted_name_fails(
    monkeypatch: pytest.MonkeyPatch,
    catalog: CatalogService,
    principal: PrincipalRef,
    tmp_path: Path,
) -> None:
    """The guard stands where the catalog writes: dropping an entry breaks the write."""
    catalog.create_environment(
        principal,
        name="dev",
        storage=StorageConfig(scheme="file", root=f"file://{tmp_path}", options={}),
    )
    monkeypatch.setattr(stored_names, "STORED_NAMES", ())
    with pytest.raises(RuntimeError, match=r"lakana\.history-key"):
        catalog.history(
            principal,
            TableRef.from_dotted("dev", "gold.t"),
            pa.table({"id": [1], "v": ["a"]}),
            key=("id",),
            expected_snapshot_id="none",
        )


def test_an_entry_says_what_it_holds() -> None:
    assert all(isinstance(entry, StoredName) and entry.text.endswith(".") for entry in STORED_NAMES)
