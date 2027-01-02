"""Guards: server tests never share a fixed storage root, a catalog database or an app's routes."""

import dataclasses
import functools
import os
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi import routing as fastapi_routing
from fastapi.testclient import TestClient
from scripts.test_support.no_flush import fsync_without_flush
from sqlalchemy import inspect, text

from lakana_core.db import create_engine
from lakana_core.models import Base
from lakana_core.storage.fsspec_storage import FsspecStorage
from lakana_server.api.platform.whoami import router as whoami_router
from lakana_server.app import ROUTERS, create_app
from lakana_server.deps import get_principal
from lakana_server.settings import Settings
from tests.conftest import AUTH_HEADER


def test_no_server_test_hard_codes_a_tmp_storage_root() -> None:
    """Every storage root comes from `tmp_path`, so runs can't interfere or leak files."""
    tests = Path(__file__).parent
    offenders = [
        f"{path.relative_to(tests)}:{n}"
        for path in tests.rglob("*.py")
        if path.name != Path(__file__).name
        for n, line in enumerate(path.read_text().splitlines(), start=1)
        if "file:///tmp/lakana-test" in line
    ]

    assert not offenders, offenders


@pytest.mark.parametrize("attempt", ["first", "second"])
def test_every_test_gets_a_catalog_of_its_own_with_the_full_schema(
    attempt: str, settings: Settings, catalog_template: Path, tmp_path: Path
) -> None:
    """A test's database is a fresh copy: the schema is complete and nothing leaks in or out.

    Both parametrized runs first check that no earlier test's write is visible, then write,
    so whichever runs second (in any order, in any process) would see a leak.
    """
    database = Path(settings.database.url.removeprefix("sqlite:///"))
    assert database.parent == tmp_path
    assert database != catalog_template
    engine = create_engine(settings.database)
    try:
        assert set(inspect(engine).get_table_names()) >= set(Base.metadata.tables)
        with engine.begin() as connection:
            assert not inspect(connection).has_table("leak_probe")
            connection.execute(text("CREATE TABLE leak_probe (attempt TEXT)"))
            connection.execute(text("INSERT INTO leak_probe VALUES (:a)"), {"a": attempt})
    finally:
        engine.dispose()
    with sqlite3.connect(f"file:{catalog_template}?mode=ro", uri=True) as template:
        names = {row[0] for row in template.execute("SELECT name FROM sqlite_master")}
    assert "leak_probe" not in names


def test_the_catalog_template_cannot_be_written(catalog_template: Path) -> None:
    """The shared template is read-only, so a test that opened it by mistake fails loudly."""
    assert not catalog_template.stat().st_mode & 0o222


def test_a_test_database_skips_fsync_but_keeps_every_production_pragma(
    settings: Settings,
) -> None:
    """Commits in tests skip the disk flush; WAL, foreign keys and busy timeout stay as shipped.

    A unit test cannot observe durability across a power cut, so flushing every commit to
    disk only costs time. Everything a test can observe comes from the production pragmas.
    """
    engine = create_engine(settings.database)
    try:
        with engine.connect() as connection:
            pragma = connection.exec_driver_sql
            assert pragma("PRAGMA synchronous").scalar() == 0
            assert pragma("PRAGMA journal_mode").scalar() == "wal"
            assert pragma("PRAGMA foreign_keys").scalar() == 1
            assert pragma("PRAGMA busy_timeout").scalar_one() > 0
    finally:
        engine.dispose()


def test_a_stored_file_skips_the_flush_but_lands_under_its_name(tmp_path: Path) -> None:
    """Local storage's syncs wait for no disk in tests, yet the object is written and renamed.

    The stand-in still refuses a closed descriptor, as `os.fsync` does.
    """
    assert os.fsync is fsync_without_flush
    FsspecStorage(f"file://{tmp_path}/lake", {}).write("a/b.bin", b"data")
    assert (tmp_path / "lake" / "a" / "b.bin").read_bytes() == b"data"
    assert os.listdir(tmp_path / "lake" / "a") == ["b.bin"]
    descriptor = os.open(tmp_path, os.O_RDONLY)
    os.close(descriptor)
    with pytest.raises(OSError):
        os.fsync(descriptor)


def _build_route_contexts(settings: Settings) -> None:
    """Build an app and every route context it has, so the cache holds them for the next app.

    FastAPI builds an app's contexts only when it first matches a request or a caller walks its
    routes, not in `create_app`.

    Parameters
    ----------
    settings
        Configuration of the app.
    """
    assert list(fastapi_routing.iter_route_contexts(create_app(settings).router.routes))


def test_a_shared_route_context_equals_a_fresh_build(
    settings: Settings, _route_contexts_built_once: Callable[..., Any]
) -> None:
    """Every route context an app gets from the process-wide cache is what FastAPI would build.

    The first app of the process filled the cache (`_route_contexts_built_once` in
    `conftest.py`); this app's contexts are copies. Each is compared, field by field, with one
    built afresh by the original FastAPI function for this app; a field without value equality
    by its `repr`, which spells out every model, parameter and dependency.
    """
    build = _route_contexts_built_once
    _build_route_contexts(settings)
    app = create_app(settings)
    compared = 0
    for included in app.router.routes:
        if not isinstance(included, fastapi_routing._IncludedRouter):
            continue
        for shared in included.effective_route_contexts():
            route = shared.original_route
            if not isinstance(route, fastapi_routing.APIRoute):
                continue
            fresh = build(
                fastapi_routing._EffectiveRouteContext,
                original_route=route,
                include_context=included.include_context,
            )
            assert shared is not fresh
            assert shared.dependency_overrides_provider is app
            for field in dataclasses.fields(fresh):
                mine, theirs = getattr(shared, field.name), getattr(fresh, field.name)
                # Pydantic's `FieldInfo` (inside models and dependencies) has no value equality.
                assert mine == theirs or repr(mine) == repr(theirs), (route.path, field.name)
            compared += 1
    assert compared > 100


def test_an_app_reads_only_its_own_dependency_overrides(settings: Settings) -> None:
    """Two apps share route contexts, yet a dependency override in one leaves the other alone."""

    def refuse() -> None:
        raise HTTPException(status_code=418)

    overridden = create_app(settings)
    overridden.dependency_overrides[get_principal] = refuse
    with TestClient(overridden) as first, TestClient(create_app(settings)) as second:
        assert first.get("/api/v1/whoami", headers=AUTH_HEADER).status_code == 418
        assert second.get("/api/v1/whoami", headers=AUTH_HEADER).status_code == 200


def test_a_route_changed_after_a_build_gets_a_context_of_its_own(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A route whose endpoint a test swapped gets a context of the new endpoint, not a stale one.

    `test_session_parity.py` wraps every endpoint this way to see which handlers run.
    """
    _build_route_contexts(settings)
    route = next(r for r in whoami_router.routes if isinstance(r, fastapi_routing.APIRoute))

    @functools.wraps(route.endpoint)
    def refuse(*args: object, **kwargs: object) -> None:
        raise HTTPException(status_code=418)

    monkeypatch.setattr(route, "endpoint", refuse)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/v1/whoami", headers=AUTH_HEADER).status_code == 418


def test_a_second_app_reuses_the_kept_route_contexts(settings: Settings) -> None:
    """Two apps' contexts of an included route share the dependency tree built for the first.

    If a FastAPI upgrade stopped building contexts through the patched function, every app
    would build its own again (0.35 s each) and every other check here would still pass.
    """
    included = {id(route) for router in ROUTERS for route in router.routes}
    first, second = (
        {
            (context.path, tuple(sorted(context.methods or ()))): context
            for context in fastapi_routing.iter_route_contexts(create_app(settings).router.routes)
            if id(context.original_route) in included
        }
        for _ in range(2)
    )
    assert first.keys() == second.keys()
    assert len(first) > 100
    for key, context in first.items():
        assert second[key].dependant is context.dependant, key
