# Connect an AI agent

After this guide an AI agent on your machine, such as a coding assistant, can look up your tables,
columns, glossary terms and lineage in Lakana by itself. It uses the Model Context Protocol (MCP),
which most programs that run agents support. The agent can read this information and change nothing.

1. Install the command line with the extra `mcp`: `pip install "lakana[mcp]"`.
2. Sign in with `lakana login`, if you have not yet. The agent uses this sign-in, so it sees what you
   may see. For less, sign in as somebody with fewer rights under a second profile, and put
   `"--profile", "<name>"` before `"mcp"` below.
3. Name the command in the settings of the agent's program. Many programs read a block like this one;
   the documentation of yours says in which file:

   ```json
   {
     "mcpServers": {
       "lakana": {
         "command": "lakana",
         "args": ["mcp", "serve"]
       }
     }
   }
   ```

   When the program does not find `lakana`, write the full path, which `which lakana` prints.

The program starts the command and ends it; you do not run it yourself. Ask the agent, for example,
which tables hold your sales. [Tools for AI agents](../reference/mcp-tools.md) lists what it can call.

## Before you connect it

- **What the agent reads leaves your machine** when its model runs at a provider: names,
  descriptions, SQL and file texts go there. Check that your organisation allows it.
- **Descriptions and files can hold text that tries to give the agent orders.** Lakana tells the
  agent to treat them as data, and its tools cannot change anything. Another tool of the same agent
  may, so read what it wants to do before you agree.
