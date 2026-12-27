"""Loads the memory limit, the temp cleanup and the CI test selection for the tests below."""

import os
from collections.abc import Iterator

import pytest
from scripts.pytest_memory_limit import pytest_configure
from scripts.pytest_selection import pytest_collection_modifyitems
from scripts.pytest_writable_tmp import _writable_temp_trees
from scripts.test_support.ports import release_closed_ports
from scripts.test_support.postgres import stop_shared_postgres
from scripts.test_support.seaweedfs import stop_shared_seaweedfs
from scripts.test_support.starlette_client import TestClient as _TestClientOnHttpx

__all__ = [
    "_TestClientOnHttpx",
    "_writable_temp_trees",
    "pytest_collection_modifyitems",
    "pytest_configure",
]

# A checkout has no built interface, and a server that should serve one without its files does not
# start. Tests of the interface turn it on with a stand-in build.
os.environ.setdefault("LAKANA_UI__ENABLED", "false")
# Typer decides once, when its renderer is first loaded, whether GitHub Actions is a terminal; the
# width of an error then depended on which test of the process came first.
os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"


@pytest.fixture(autouse=True)
def _release_closed_ports() -> Iterator[None]:
    """Free the ports `closed_port` reserved for the test, in all four packages.

    Yields
    ------
    None
        Control to the test.
    """
    yield
    release_closed_ports()


def pytest_unconfigure(config: pytest.Config) -> None:
    """Stop the shared Postgres and SeaweedFS servers, if a test of this process started them.

    Parameters
    ----------
    config
        Pytest's configuration (unused).
    """
    del config
    stop_shared_postgres()
    stop_shared_seaweedfs()
