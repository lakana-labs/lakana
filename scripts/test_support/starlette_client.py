"""Keeps Starlette's test client on httpx, whatever else is installed.

`starlette.testclient` takes httpx2 when it finds it. The MCP library brings httpx2, so the test
client would change with an extra of `lakana` that the server does not use. The SDK works with
httpx, and the end-to-end tests drive it through that test client: its answers and errors must be
httpx's. Imported by ``packages/conftest.py`` before any test imports the test client.
"""

from __future__ import annotations

import sys

_KEPT = sys.modules.get("httpx2")
# `None` makes `import httpx2` raise ModuleNotFoundError, as if it were not installed.
sys.modules["httpx2"] = None  # ty: ignore[invalid-assignment]
try:
    import starlette.testclient
finally:
    if _KEPT is None:
        del sys.modules["httpx2"]
    else:
        sys.modules["httpx2"] = _KEPT

TestClient = starlette.testclient.TestClient
"""The client, for whoever wants to see which library it is built on."""
