"""`lakana bundle upgrade` knows what the upgrade notes ask of a person.

Every section of the notes after 0.26.0 needs a decision here, so a new one fails this test until
somebody has made it. A new paragraph in an old section does not: the release checklist in
`docs/agent/release.md` asks for that.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import sqlalchemy as sa

from lakana.cli.deploy import _asks
from lakana.cli.deploy._bundle_files import release_key
from lakana_core.models import Base

ROOT = Path(__file__).resolve().parents[2]

NOTHING = "asks nothing that must be done before a bundle's upgrade"
STEP = "is a sentence in RELEASE_STEPS"

DECIDED = {
    "File rewrites by another engine are compared": NOTHING,
    "Maintenance leaves unused files alone during every write": NOTHING,
    "Stored results of queries are deleted after 30 days": "LAKANA_QUERY_RESULTS__KEEP_DAYS",
    "A query gets half of its worker's memory": NOTHING,
    "Small queries and some joins are faster": NOTHING,
    "A query that runs out of memory is tried once more": NOTHING,
    "The answer to a cancel of somebody else's query": NOTHING,
    "One command upgrades a Compose bundle": NOTHING,
    "A server stopped in the middle of a commit is noticed within minutes": NOTHING,
    "One account uses at most half of the upload and download slots": NOTHING,
    "Several servers can start together": NOTHING,
    "Workers on several hosts": "LAKANA_LAUNCHER__EGRESS_REFUSED",
    "Small files of a table can be merged": NOTHING,
    "Metrics for a monitoring system": NOTHING,
    "The server can tell you about a newer release": NOTHING,
    "What each repository and table uses": NOTHING,
    "Nested columns are checked more strictly": NOTHING,
    "Numbers in a table's write properties have limits": NOTHING,
    "Fields inside a nested column can have any name": NOTHING,
    "A NULL list of structs stays NULL": NOTHING,
    "A damaged manifest is refused": NOTHING,
    "Queries larger than their memory can use the disk": (
        "LAKANA_QUERY_LIMITS__MAX_TEMP_DIRECTORY_SIZE"
    ),
    "A busy server lets requests take turns": NOTHING,
    "A worker short of memory hands its work back": "LAKANA_WORKER_MEMORY",
    "AI agents can work with Lakana": NOTHING,
    "The audit log names the personal access token": NOTHING,
    "New Parquet files use version 2 data pages": STEP,
    "Some JSON files are no longer read": STEP,
}
"""Each section: nothing, a sentence, or the setting that `settings_in_the_way` looks at."""


def _sections() -> dict[str, str]:
    """Read the sections of the notes after 0.26.0.

    Returns
    -------
    dict
        Each section and the release it belongs to; `next` for the one to come.
    """
    text = (ROOT / "docs/site/explanation/upgrades.md").read_text("utf-8")
    found, release = {}, ""
    for line in text.splitlines():
        if line.startswith("## "):
            named = re.fullmatch(r"## Notes for (?:the (next) release|(\d+\.\d+\.\d+))", line)
            release = (named[1] or named[2]) if named else ""
            key = release_key(release)
            if key is not None and key <= (0, 26, 0, "z", 0):
                release = ""
        elif line.startswith("### ") and release:
            found[line.removeprefix("### ").removesuffix(" (breaking)")] = release
    return found


def test_every_section_of_the_notes_is_decided() -> None:
    """A step nobody told the command about would be missed by whoever upgrades with it."""
    assert set(_sections()) == set(DECIDED)


def test_each_decision_is_kept_in_the_command() -> None:
    """A release with a step has its sentence, and a setting is one the command looks at."""
    sections = _sections()
    asked = {sections[name] for name, decided in DECIDED.items() if decided == STEP}
    assert asked == set(_asks.RELEASE_STEPS)
    code = Path(_asks.__file__).read_text("utf-8")
    settings = {decided for decided in DECIDED.values() if decided.startswith("LAKANA_")}
    assert [name for name in settings if name not in code] == []


def test_the_question_about_results_is_asked_from_the_right_release_on() -> None:
    """Whoever comes from the last release before the deletion is asked; the notes name it."""
    notes = (ROOT / "docs/site/explanation/upgrades.md").read_text("utf-8")
    after = notes.split("### Stored results of queries are deleted after 30 days")[1]
    before = re.search(r"^## Notes for (\d+\.\d+\.\d+)$", after, re.M)
    assert before is not None
    assert before[1] == _asks.LAST_TO_KEEP_ALL_RESULTS


def test_projects_with_python_assets_are_found_in_the_catalog() -> None:
    """Only what is deployed now counts: not an earlier version, nor a deleted environment."""
    engine = sa.create_engine("sqlite://")
    Base.metadata.create_all(engine)
    tables, now = Base.metadata.tables, datetime(2027, 1, 1, tzinfo=UTC)

    def fill(table: str, **values: object) -> dict[str, object]:
        """Insert a row, with something in every column that needs a value.

        Parameters
        ----------
        table
            The table.
        **values
            What matters.

        Returns
        -------
        dict
            The row.
        """
        row = dict(values)
        for column in tables[table].columns:
            if column.name in row or column.nullable:
                continue
            made = {"Uuid": uuid4(), "UTCDateTime": now, "JSON": [], "Boolean": False, "Integer": 0}
            row[column.name] = made.get(type(column.type).__name__, "x")
        with engine.begin() as connection:
            connection.execute(tables[table].insert().values(**row))
        return row

    def deploy(name: str, *paths: str, gone: bool = False, current: bool = True) -> None:
        """Deploy a project.

        Parameters
        ----------
        name
            Its name.
        *paths
            Its files.
        gone
            Into an environment that was deleted since.
        current
            Whether the version is still the deployed one.
        """
        env = fill("environments", name=name, deleted_at=now if gone else None)
        repository = fill("repositories", name=name)
        both = {"environment_id": env["id"], "repository_id": repository["id"]}
        version = fill("job_versions", **both, commit_sha=name)
        for path in paths:
            fill("project_files", job_version_id=version["id"], path=path, path_sha256=path)
        used = version if current else fill("job_versions", **both, commit_sha="later")
        fill("environment_deployments", **both, current_job_version_id=used["id"])

    deploy("ml", "assets/a/b.sql", "assets/a/c.PY", "assets/a/d.py")
    deploy("only-sql", "assets/a/b.sql")
    deploy("deleted", "assets/a/b.py", gone=True)
    deploy("was-python", "assets/a/b.py", current=False)
    with engine.connect() as connection:
        found = connection.execute(sa.text(_asks.PYTHON_PROJECTS)).scalars().all()
    assert found == ["ml"]
