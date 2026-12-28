#!/usr/bin/env bash
set -euo pipefail
# How the how-to starts the MCP server for several agents. run.sh runs the command of each region
# with a free port appended, so that two runs never fight over the default port; for the first one it
# sets LAKANA_URL to the example's own instance.

# docs:start serve
lakana mcp serve --http --allow deploys
# docs:end serve

# docs:start behind-a-proxy
lakana --url https://lakana.example.com mcp serve --http --public-url https://mcp.example.com
# docs:end behind-a-proxy
