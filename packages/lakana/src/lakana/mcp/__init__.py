"""The MCP server: Lakana's catalog and metadata graph as tools for AI agents.

`lakana mcp serve` runs it. Every tool calls the public SDK with the signed-in person's or
service account's token, so an agent sees exactly what that identity may see: this package
grants nothing and opens no route of its own.

The Python names in this package are internal. What is promised
(``docs/site/reference/stability.md``) are the tools: their names, parameters and answers, listed
in `lakana.mcp._tools.TOOLS` and pinned in ``docs/contract/mcp.json``.

Its modules need the library that ``pip install 'lakana[mcp]'`` brings, so nothing outside this
package imports them before `lakana mcp serve` runs.
"""
