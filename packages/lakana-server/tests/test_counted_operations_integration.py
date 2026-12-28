"""The counted operations on Postgres and an object store: every request on the wire.

The object store is reached through a proxy that counts (`CountingProxy`), so the requests of the
query process, of pyiceberg and of Lakana's own storage are all seen, retries included. The
statements are held to the same baseline as on SQLite.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from scripts import counted_operations as counted
from scripts.test_support.counting import BYTES, CountingProxy, recording

from lakana_server.app import create_app
from tests.counted_world import OPERATIONS, World, build_world, hold_to_baseline, one_token_note
from tests.python_asset_helpers import TOKEN, running_services

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def proxied(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[World, CountingProxy]]:
    """Make the data once for the module, with the counting proxy before the object store.

    Parameters
    ----------
    tmp_path_factory
        For the project's repository.

    Yields
    ------
    tuple of (World, CountingProxy)
        The world and the proxy its storage goes through.
    """
    with running_services(tmp_path_factory) as services:
        options = dict(services.storage["options"])  # ty: ignore[no-matching-overload]
        store = options["s3.endpoint"].removeprefix("http://")
        with (
            one_token_note(),
            CountingProxy(store) as proxy,
            TestClient(create_app(services.settings)) as client,
        ):
            options["s3.endpoint"] = proxy.endpoint
            storage = {"scheme": "s3", "root": "s3://lakana/counted", "options": options}
            yield build_world(client, services.roots, TOKEN, storage), proxy


@pytest.mark.parametrize("operation", OPERATIONS)
def test_an_operation_needs_no_more_than_its_baseline(
    proxied: tuple[World, CountingProxy], operation: str
) -> None:
    world, proxy = proxied
    with recording(world.engine) as recorder, proxy.counting() as wire:
        OPERATIONS[operation](world)
    world.settle()
    counts = recorder.counts()
    counts.pop(BYTES, None)  # the bytes on the wire are counted in their place
    hold_to_baseline(
        operation, {counted.EVERYWHERE: counts, counted.OBJECT_STORE: wire.counts()}, recorder
    )
