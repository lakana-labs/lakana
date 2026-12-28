# Connect an AI agent

After this guide an AI agent on your machine, such as a coding assistant, can look up your tables,
columns, glossary terms and lineage in Lakana, query the tables, and find out why a run failed. It
uses the Model Context Protocol (MCP), which most programs that run agents support. The agent can
read, and stop queries of yours that read, and change nothing else, unless you
[let it](#let-it-start-runs-and-deploy).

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

## Let it start runs and deploy

Say what the agent may do with `--allow`, once for each kind:

| Option | What the agent may do |
|---|---|
| `--allow dry-runs` | try out a deploy, which changes nothing: which tables it would add, change or remove |
| `--allow runs` | start, cancel and resume runs, which build tables again |
| `--allow deploys` | deploy a commit and roll back to one, and try out a deploy |

```json
{
  "mcpServers": {
    "lakana": {
      "command": "lakana",
      "args": ["--profile", "agent", "mcp", "serve", "--allow", "runs", "--allow", "deploys"]
    }
  }
}
```

1. **Give the agent a token of its own.** Sign in once more under another profile: `lakana login
   --profile agent --browser` creates a new token for it and saves it. Without the web interface, issue
   a token with `lakana token issue` and paste it with `--paste`. Name the profile as above. The
   [audit log](export-and-keep-the-audit-log.md#which-token-acted) then tells what the agent did from
   what you did: `lakana audit list --token-key-id <key id>` lists it. For an agent that several people
   use, create a service account.
2. **Name each protected environment it may touch** with `--allow-protected prod`. Without that every
   tool of the table refuses a protected environment, also one that becomes protected later.
3. **Read what you are asked.** When the agent's program supports it, a window asks you before each
   change and names the environment, the repository and the commit, job or run, or every pattern of
   tables. **Every table of the project** in it means just that. Without your yes nothing happens. When the program cannot ask, starting it with `--allow` is your consent to every
   change; many programs then have a setting to confirm each call of a tool.

The options are a guard against mistakes, not a limit of what the agent's sign-in may do: an agent that
can run commands on your machine can use `lakana` itself with that sign-in. What limits it for certain
are the rights of the person or service account it signs in as, so give that account only the
[roles](../reference/access.md) it needs.

The agent deploys only commits of repositories that are registered in Lakana, by their full id, and only
commits that a branch or tag there contains. Whoever can push a branch to such a repository can
therefore offer the agent a commit: look at the commit before you agree. It cannot grant rights, read or
write secrets, change policies, or drop or maintain tables, with any option.
[Tools for AI agents](../reference/mcp-tools.md#changing-things-allow) has the details, also of what
happens when a connection breaks.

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
  tells the agent to treat them as data, and without `--allow` its tools cannot change your tables. With
  it, or with another tool of the same agent, such a text can do harm, so read what the agent wants to
  do before you agree.
