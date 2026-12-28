"""Hatchling metadata hook: pin `lakana[server]` to this exact release and add the other extras.

hatch-vcs resolves every workspace package's version from the same git tag
(`raw-options.root = "../.."` in each package's `[tool.hatch.version]`), so
`lakana-server`/`lakana-worker` can be pinned to precisely this build's own
version with no hand-edited version anywhere (rule 3): hatchling resolves
`project.version` before any metadata hook's `update()` runs
(`hatchling.metadata.core.ProjectMetadata.core`), so `metadata["version"]`
below is already the real, resolved version.

The hook also declares the `assets` extra, which adds polars for projects with
Python assets (`lakana.runner` needs it; the SDK and CLI do not), and `mcp`, which adds the
MCP library that `lakana mcp serve` runs on, and what serves it over HTTP (nothing else imports
them).
"""

from __future__ import annotations

from typing import Any

from hatchling.metadata.plugin.interface import MetadataHookInterface


class ServerExtraMetadataHook(MetadataHookInterface):
    """Sets the extras: `server`, pinned to this build's own version, `assets` and `mcp`."""

    def update(self, metadata: dict[str, Any]) -> None:
        """Pin the `server` extra's two packages to `metadata["version"]`; add `assets` and `mcp`.

        Parameters
        ----------
        metadata
            The `project` table, mutated in place.
        """
        version = metadata["version"]
        metadata["optional-dependencies"] = {
            "server": [f"lakana-server=={version}", f"lakana-worker=={version}"],
            "assets": [
                "polars>=1.30",
                "fastexcel>=0.21",
                "obstore>=0.12,<0.13",
                "adbc-driver-manager>=1.13",
                "adbc-driver-postgresql>=1.13",
                "adbc-driver-sqlite>=1.13",
                "PyMySQL>=1.2.3",
            ],
            # `lakana.mcp._http` builds on the last two itself, on uvicorn's class of a connection
            # too, so an older release than the tested one is not enough.
            "mcp": ["mcp>=2.4,<3", "uvicorn>=0.58,<1", "starlette>=1.6,<2"],
        }
