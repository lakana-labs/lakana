"""The tools of the MCP server: the one registry.

The server, the contract snapshot (``docs/contract/mcp.json``) and the reference page
(``docs/site/reference/mcp-tools.md``) are all made from `TOOLS`. A tool's name, its parameters
and the fields of its answer are promised (``docs/site/reference/stability.md``).

The texts of the tools are fixed. Nothing a table, a file or a person wrote ever becomes part of a
tool's description; it is returned in the fields of an answer only.
"""

from __future__ import annotations

from lakana.mcp._catalog import CATALOG_TOOLS
from lakana.mcp._changes import CHANGE_TOOLS
from lakana.mcp._data import DATA_TOOLS
from lakana.mcp._operations import OPERATION_TOOLS
from lakana.mcp._tool import Tool

TOOLS: tuple[Tool, ...] = (*CATALOG_TOOLS, *DATA_TOOLS, *OPERATION_TOOLS, *CHANGE_TOOLS)
"""Every tool, in the order in which agents and the reference see them; some need ``--allow``."""
