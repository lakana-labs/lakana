# Connect an AI agent

After this guide an AI agent on your machine, such as a coding assistant, can look up your tables,
columns, glossary terms and lineage in Lakana, query the tables, and find out why a run failed. It
uses the Model Context Protocol (MCP), which most programs that run agents support. The agent can
read, and stop queries of yours that read, and change nothing else.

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
which tables hold your sales, how much each region sold last month, or why last night's run failed.
[Tools for AI agents](../reference/mcp-tools.md) lists what it can call.

## Keep the rows from the agent

To let an agent work with names and definitions, but not with the contents of your tables, start the
command with `--metadata-only`:

```json
{
  "mcpServers": {
    "lakana": {
      "command": "lakana",
      "args": ["mcp", "serve", "--metadata-only"]
    }
  }
}
```

The agent then cannot run a query, preview a table or read a task's log, and the errors of tasks and
checks, which may quote a value, are left out. Names, labels, descriptions, SQL, definitions and
their files still go to its model: a value that somebody wrote into one of them goes with it.

The option limits these tools, not the agent. One that can run commands on your machine can also run
`lakana sql` with your sign-in. To rule that out, let it run no commands, or sign in as somebody who
may not query the tables.

## Before you connect it

- **What the agent reads leaves your machine** when its model runs at a provider: names,
  descriptions, SQL and file texts go there, and so do rows, errors and logs without
  `--metadata-only`. Check that your organisation allows it.
- **Row filters and column masks apply** as they do to you. What they do not hide from you, the agent
  can read.
- **Queries cost computing time.** The tools that run them are marked as read-only, so many programs
  run them without asking you. If yours should ask, set that for `run_query` and `preview_table` in its
  settings.
- **Descriptions, files, rows and logs can hold text that tries to give the agent orders.** Lakana
  tells the agent to treat them as data, and its tools cannot change your tables. Another tool of the same agent
  may, so read what it wants to do before you agree.
