# Let an AI agent work with Lakana

After this guide an AI agent, such as a coding assistant, can look up your tables, columns, glossary
terms and lineage in Lakana, query the tables, and find out why a run failed. If you want, it can also
start runs and deploy. You can give it an account and a token of its own, serve the agents of a whole
team, and see in the audit log what each of them did.

The agent's program must support the Model Context Protocol (MCP), as most do.
[Tools for AI agents](../reference/mcp-tools.md) lists what the agent can call.

Which part you need:

- **An agent on your own machine:** [Set it up on your machine](#set-it-up-on-your-machine).
- **Limits:** [an account of its own](#give-the-agent-an-account-of-its-own),
  [no rows](#keep-the-rows-from-the-agent), [changes only when you allow them](#let-it-start-runs-and-deploy).
- **Agents of several people, or on other machines:** [Serve a team over HTTP](#serve-a-team-over-http).
- **Before any of it:** [Before you connect it](#before-you-connect-it).

## Set it up on your machine

1. Install the command line with the extra `mcp`: `pip install "lakana[mcp]"`.
2. Sign in with `lakana login`, if you have not yet. The agent uses this sign-in, so it sees what you
   may see.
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

Set up like this, the agent can read, and stop queries of yours that read. It can change nothing else
through its tools.

## Give the agent an account of its own

With your sign-in the agent may see all that you may see, and the audit log shows its work as yours. Two
steps change that. Take the first one at least when the agent may change something.

**A token of its own.** Sign in once more under another profile: `lakana login --profile agent --browser`
creates a new token for it and saves it. Without the web interface, issue a token with `lakana token
issue` and paste it with `--paste`. The agent keeps your rights, and the audit log tells its token from
yours.

**A service account with only the rights it needs.** An administrator creates it. This one may read and
query the tables of `dev`, and nothing else:

<!-- source: docs/examples/let-an-ai-agent-work/run.sh#account -->
```bash
lakana principal create coding-agent --type SERVICE_ACCOUNT
lakana grant create --principal coding-agent --role ANALYST --kind ENVIRONMENT --env dev
```

For less than a whole environment, grant the single actions: `READ_ENVIRONMENT` and `SUBMIT_QUERY` on the
environment, and `READ_TABLE` on each namespace or table it may read
([what each role and action allows](../reference/access.md)). Then issue its token, which is shown once:

<!-- source: docs/examples/let-an-ai-agent-work/run.sh#token -->
```bash
lakana token issue coding-agent mcp
```

Save it under a profile with `lakana login --profile agent --paste`, and name the profile in the settings
of the agent's program:

```json
{
  "mcpServers": {
    "lakana": {
      "command": "lakana",
      "args": ["--profile", "agent", "mcp", "serve"]
    }
  }
}
```

The rights of the account are the limit that holds for certain. The options in the next two sections
only take tools away: an agent that can run commands on your machine can use `lakana` itself, with every
sign-in it finds there, yours included. To rule that out, let it run no commands, or run it as another
user of the machine or on another machine.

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

The option limits these tools, not the account. For a limit that also holds outside them, give the agent an
account with the role `VIEWER` instead of `ANALYST`: with any program, that one can run no query and no
preview. What a viewer sees of tables, runs and artifacts, it still sees.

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

1. **Give its account the right as well,** `DEPLOY` or `RUN` on the environment. The option alone gives no
   right:

    <!-- source: docs/examples/let-an-ai-agent-work/run.sh#may-deploy -->
    ```bash
    lakana grant create --principal coding-agent --action DEPLOY --kind ENVIRONMENT --env dev
    ```

2. **Name each protected environment it may touch** with `--allow-protected prod`. Without that every
   tool of the table refuses a protected environment, also one that becomes protected later. With it,
   each change there still needs a person's yes.
3. **Read what you are asked.** When the agent's program supports it, a window asks you before each
   change and names the environment, the repository and the commit, job or run, or every pattern of
   tables. **Every table of the project** in it means just that. Without your yes nothing happens. When
   the program cannot ask, starting the command with `--allow` is your consent to every change outside
   protected environments; many programs then have a setting to confirm each call of a tool.

**In a protected environment every change needs a person's yes.** A program that cannot ask for it is
refused there with `confirmation_needed`; only the dry run, which changes nothing, works without a question.
Then use a program that can ask, or [let CI deploy](deploy-from-github-actions.md). You can cancel a run
yourself at any time, with `lakana runs cancel` or in the web interface.

The agent deploys only commits of repositories that are registered in Lakana, by their full id, and only
commits that a branch or tag there contains. Whoever can push a branch to such a repository can
therefore offer the agent a commit: look at the commit before you agree.
[Tools for AI agents](../reference/mcp-tools.md#changing-things-allow) has the details, also of what
happens when a connection breaks.

### An agent that runs without a person

An agent that works on a schedule has nobody to answer a question. Many programs then close every
question at once, and Lakana takes that as a no: nothing is changed. Start the command with
`--unattended` for such an agent:

```json
{
  "mcpServers": {
    "lakana": {
      "command": "lakana",
      "args": ["--profile", "nightly-agent", "mcp", "serve", "--allow", "runs", "--unattended"]
    }
  }
}
```

Outside protected environments nobody is asked any more: `--allow` is your consent to every change of that
kind, whatever led the agent to it, a text that it read in a table included. So use it only when

- the agent has a service account and a token of its own,
- that account has the rights for this one task and no others, and
- a wrong run or deploy there does no lasting harm.

**The option does not hold in a protected environment.** A change there needs a person's yes as always, so an
agent without a person changes nothing in it. Let it work in an environment that is not protected, and take
the result over yourself or [with CI](deploy-from-github-actions.md).

## Serve a team over HTTP

One process can serve the agents of several people, for example when they run on other machines, or when
nobody should install the command line. It has no sign-in of its own: each agent sends a token with every
request, and gets what the person or service account behind that token may see.

1. Set `LAKANA_URL` to the address of your Lakana and start the command:

    <!-- source: docs/examples/let-an-ai-agent-work/serve.sh#serve -->
    ```bash
    lakana mcp serve --http --allow deploys
    ```

    It listens on `127.0.0.1`, port 8766, so only programs on the same machine reach it. It does not
    use your profile or `LAKANA_TOKEN`.

2. Issue a token for each agent, as [above](#give-the-agent-an-account-of-its-own).
3. Name the address and the token in the settings of the agent's program. The names of the fields differ
   between programs; what every one must send is the header `Authorization` with the word `Bearer`, a
   space and the token:

    ```json
    {
      "mcpServers": {
        "lakana": {
          "type": "http",
          "url": "https://mcp.example.com/mcp",
          "headers": {"Authorization": "Bearer <token>"}
        }
      }
    }
    ```

    The file then holds the token. Keep it out of git, and let nobody else read it. Many programs can take
    the token from an environment variable instead.

**The options hold for everybody who uses the process.** `--allow deploys` offers the deploy tools to
each agent, and only the rights of its token decide whether a deploy goes through. Start one process for
each purpose, on a port of its own: one with `--metadata-only`, say, and one with `--allow deploys` for the
few who deploy. `--unattended` holds for everybody too: people whose agents should ask them need a process
without it.

### For other machines: a reverse proxy with TLS

The command speaks plain HTTP, in which anybody on the way can read the tokens. Let it listen on
`127.0.0.1` only and put a reverse proxy with TLS in front of it. Name the address that the agents use:

<!-- source: docs/examples/let-an-ai-agent-work/serve.sh#behind-a-proxy -->
```bash
lakana --url https://lakana.example.com mcp serve --http --public-url https://mcp.example.com
```

This configuration of nginx does it, and limits what one client address can do:

<!-- not tested: configuration of a reverse proxy (nginx), which is not Lakana's and not parsed here -->
```
limit_conn_zone $binary_remote_addr zone=mcp_connections:10m;
limit_req_zone $binary_remote_addr zone=mcp_requests:10m rate=20r/s;

server {
    listen 443 ssl;
    server_name mcp.example.com;
    ssl_certificate /etc/ssl/mcp.example.com.pem;
    ssl_certificate_key /etc/ssl/mcp.example.com.key;

    limit_conn mcp_connections 50;           # open connections of one client address
    limit_req zone=mcp_requests burst=50;    # its requests per second
    client_max_body_size 1m;

    location / {
        proxy_pass http://127.0.0.1:8766;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_buffering off;
        proxy_read_timeout 700s;
    }
}
```

What matters in it, also for another proxy:

- **The `Host` header arrives unchanged.** The server answers only to its own address and that of
  `--public-url`, and refuses any other with 421. This keeps a web page in somebody's browser from reaching it.
- **Answers are not held back** (`proxy_buffering off`), since a question for you travels in an
  answer that is still open.
- **A request may take 11 minutes,** as long as a question for you and the call after it can last.
- **Connections and requests are limited per client address.** The server asks Lakana about every token it is
  sent, also about an invented one, and it serves at most 400 connections. People behind one address, such as
  that of an office, share its limit.

The way from the server to your Lakana needs TLS as well when Lakana is on another machine: every agent's
token travels there. Use the `https://` address, as above; with an `http://` one the command warns you. If
your machine reaches other machines through a proxy (`HTTPS_PROXY`), the server uses it for an `https://`
address, whose content the proxy cannot read. For an `http://` address it uses no proxy, since that one would read
the tokens.

A program that runs in a browser sends an `Origin` header, and is refused with 403 unless you name its
site: `--allow-origin https://agents.example.com`.

Your load balancer can ask `/healthz` whether the process runs. The answer says nothing else:

<!-- output: let-an-ai-agent-work#health -->
```text
{"status":"ok"}
```

Agents of the protocol's older version have a session, which lives in one process. When you run several
processes behind one address, send each agent always to the same one.

### From the server image

The image of the server holds the command too, so you need no Python on the machine. The Compose bundle
does not start it; run it beside the bundle:

<!-- not tested: starts a container of the released image, which the examples do not have -->
```bash
docker run -d --name lakana-mcp --restart unless-stopped \
  -p 127.0.0.1:8766:8766 -e LAKANA_PORT=8766 \
  ghcr.io/lakana-labs/lakana:<version> \
  lakana --url https://lakana.example.com \
  mcp serve --http --host 0.0.0.0 --public-url https://mcp.example.com
```

- `--host 0.0.0.0` means every address inside the container, which `-p 127.0.0.1:8766:8766` opens to this
  machine alone. The command prints a warning about it.
- `LAKANA_PORT` is for the health check of the image, which asks `/healthz` on that port.
- Use the version of your server, and update both together.

## See what the agent did

With a token of its own, all that the agent did stands under it in the
[audit log](export-and-keep-the-audit-log.md#which-token-acted). The key id is the middle part of the token,
and `lakana token list coding-agent` shows it too. Whoever may read the log lists the events, here with the
key id in the variable `key_id`:

<!-- source: docs/examples/let-an-ai-agent-work/run.sh#audit -->
```bash
lakana audit list --token-key-id "$key_id"
```

After one query and one deploy it shows:

<!-- output: let-an-ai-agent-work#audit -->
```text
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ occurred_at                      ┃ event_type               ┃ principal_id                         ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ 2026-12-27T10:53:42.944987+00:00 │ DEPLOYED                 │ 855b67fe-2bc1-4ba7-bdf2-5bc68227a60a │
│ 2026-12-27T10:53:42.407572+00:00 │ QUERY_COMPLETED          │ 855b67fe-2bc1-4ba7-bdf2-5bc68227a60a │
│ 2026-12-27T10:53:40.357928+00:00 │ AUTHENTICATION_SUCCEEDED │ 855b67fe-2bc1-4ba7-bdf2-5bc68227a60a │
└──────────────────────────────────┴──────────────────────────┴──────────────────────────────────────┘
Not shown: token_key_id, securable_table, securable_namespace, securable_environment. Use --output json to see them.
```

`--output json` adds what each event concerns, such as the commit of the deploy and the tables of the
query. Looking up names and columns is no event, for an agent as for a person.
Behind HTTP, an event that records an address has that of the MCP server, not of the agent's machine.

To end the agent's access, revoke the token. It is refused from its next request on:

<!-- source: docs/examples/let-an-ai-agent-work/run.sh#revoke -->
```bash
lakana token revoke coding-agent "$key_id" --yes
```

## What an agent can never do through these tools

- See or do more than the person or service account it signs in as. Row filters and column masks apply.
- Grant rights, change policies, read or write secrets, or create tokens, people or service accounts.
- Drop, maintain or write tables other than by a run or a deploy.
- Deploy a branch by its name, or code that is in no registered repository.
- Override what Lakana refuses.

No option of `lakana mcp serve` changes this list.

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
- **An agent that can only sign in with OAuth cannot connect yet.** Some programs, above all those that run
  in a browser, accept no token in their settings and send you to a sign-in page instead. Lakana does not
  offer that; it is planned for a later release. Use a program that can start a command or send a header.

## When it does not work

| What you see | Why, and what to do |
|---|---|
| The program finds no tools, or says that the command failed | Run `lakana mcp serve` in a terminal. It says what is missing, such as the extra `mcp`. |
| 401 | The request had no token, or Lakana refuses it: it was revoked, has expired or was cut when pasted. Issue a new one. |
| 403 with "Origin" | The program runs in a browser. Name its site with `--allow-origin`. |
| 404 for a session | The session ended after 30 minutes without a request, or the process was started again. Most programs open a new one; if yours does not, connect it again. |
| 421 | The proxy does not pass the `Host` header on, or `--public-url` is not the address the agent uses. |
| 429 | This account has too many requests under way. Wait, or give each agent an account of its own. |
| 503 | Lakana could not be reached at the address of `--url`, or too many requests wait. Programs may try again after 5 seconds. |
| `environment_protected` | Name the environment with `--allow-protected`, if the agent may touch it. |
| `not_confirmed`, though nobody saw a question | The program closed it by itself, as many do when no person is there. See [An agent that runs without a person](#an-agent-that-runs-without-a-person). |
| `confirmation_needed` | A change in a protected environment needs a person's yes, and the program cannot ask for it. Use one that can, or [let CI deploy](deploy-from-github-actions.md). |
| `permission_denied` | The account lacks the right. `lakana access explain coding-agent --scope dev` shows which it has. |

The threat model behind these rules is in the repository, in
[docs/security/threat-model.md](https://github.com/lakana-labs/lakana/blob/main/docs/security/threat-model.md#ai-agents-m8b).
