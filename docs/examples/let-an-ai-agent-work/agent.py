"""What an agent's program does with the tools of Lakana, without a model: call them in turn.

Usage: agent.py URL COMMIT, with the token in AGENT_TOKEN. It prints one JSON object with what each
tool answered. It asks no person, so `--allow deploys` is the consent to the deploy.
"""

import asyncio
import json
import os
import sys

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


async def main(url: str, commit: str) -> None:
    """Look around, query a table and deploy a commit."""
    calls = {
        "list_environments": {},
        "list_tables": {"environment": "dev"},
        "run_query": {
            "environment": "dev",
            "sql": "SELECT station, max(celsius) AS warmest FROM bronze.readings GROUP BY station",
        },
        "describe_table": {"environment": "dev", "table": "bronze.salaries"},
        "deploy": {"environment": "dev", "repository": "analytics", "commit": commit},
    }
    answers = {}
    headers = {"Authorization": f"Bearer {os.environ['AGENT_TOKEN']}"}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=60) as http,
        Client(streamable_http_client(url, http_client=http)) as agent,
    ):
        for tool, arguments in calls.items():
            answer = await agent.call_tool(tool, arguments)
            shown = json.loads(answer.content[0].text)
            answers[tool] = {"refused": shown["code"]} if answer.is_error else shown
    print(json.dumps(answers, indent=2))


asyncio.run(main(*sys.argv[1:]))
