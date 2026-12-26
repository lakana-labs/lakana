# Give a second person access

After this guide a second person can sign in to your instance and query one environment, and
can do nothing else. You also know how to see who has access and how to take it away. You need an
instance that is running, and an administrator's profile: creating principals, grants and tokens
needs the `ADMIN` role on the instance. In local mode and in the Compose bundle the first profile
is one (see [Getting started](../tutorials/getting-started.md) and
[Deploying with Compose](deploy-with-compose.md)). The person you give access to needs the `lakana`
command on their machine and a network route to the instance. From the command line a **token** is
the way in: a secret string that stands for one person.

!!! tip "Someone who works in the web interface needs no token"
    Invite them instead: [Invite your team](invite-your-team.md) sends a link that creates their
    account, and from then on a passkey, or your identity provider
    ([Bring your team onto single sign-on](bring-your-team-onto-single-sign-on.md)), signs them in.
    Then grant them a role as below. Issue a token (the steps after the grant) only to someone who
    also works from the command line; an invited person already exists, so skip "Create the person"
    for them. Such a person can also make their own token: on their account page (**Passkeys and
    sessions** in the menu under their name), **API tokens** → **Create a token** asks for a passkey
    touch and shows the token once, with the `lakana login` command to paste it into. **Expires**
    chooses how long it works (90 days by default, up to the instance's maximum), and a notice
    shows seven days before it ends. The token carries exactly their rights. Someone who signs in through the organisation's identity provider
    confirms there instead, then presses the action again
    ([single sign-on](bring-your-team-onto-single-sign-on.md#what-linking-changes-for-a-person)).

The steps below give a person called `alice` access to the environment `dev`. Use your own names.

## Create the person

A person is a principal of the type `user`:

<!-- source: docs/examples/give-access/run.sh#create -->
```bash
lakana principal create alice --type USER
```

<!-- output: give-access#create -->
```text
Created user alice
It can do nothing yet. Next:
  lakana grant create --principal alice --role ANALYST --kind ENVIRONMENT --env ENV
  lakana token issue alice NAME
```

A principal can do nothing until it has a grant. The command prints the two steps that follow.

A program that signs in with a token of its own, such as a CI job or a scheduled load, gets a
principal of the type `SERVICE_ACCOUNT` instead (`--type SERVICE_ACCOUNT`). In the web interface,
an administrator creates one under **Settings → Access → People** with **New service account**:
type its name, then touch your passkey. It can do nothing until it has a grant, as below; its
token still comes from `lakana token issue`. While an access file manages the instance, the
service accounts are listed in that file, and the page names the file instead of offering the
button ([Keep access in a reviewed file](keep-access-in-a-reviewed-file.md)). A person comes in
through an invite, not this button ([Invite your team](invite-your-team.md)).

A new name must not look like an existing one. It is compared with every principal, active or
deactivated, after Unicode NFKC normalisation and case folding, so while `alice` exists these are
refused (409): `Alice`, `ALICE`, and the fullwidth `ａｌｉｃｅ`; `STRASSE` collides with `straße`
and `file` with `ﬁle`. A name an open invite of the web interface holds is refused the same way
until the invite is used, withdrawn or expires. A name is refused outright (422) when it holds a
control character (such as a line break), an invisible format character (such as a zero-width
space, a zero-width joiner, a soft hyphen or a direction mark) or a line or paragraph separator
(U+2028, U+2029), starts or ends with a space, or starts with a combining mark (such as an accent
with no letter before it), and when it has more than 255 characters as typed
or once normalised (a ligature such as `ﬃ` counts as three). Choose another name, or withdraw the
invite first.

## Grant the smallest set

The role `ANALYST` on one environment lets a person read every table in it and run queries. It
does not let them create tables, and it carries none of the rights to deploy, to run or to
change who may do what:

<!-- source: docs/examples/give-access/run.sh#grant -->
```bash
lakana grant create --principal alice --role ANALYST --kind ENVIRONMENT --env dev
```

<!-- output: give-access#grant -->
```text
Created grant c913f5e7-8bf0-4b21-9630-46de66a0082d (ANALYST on environment dev) to alice
```

The role `VIEWER` is smaller still: it reads tables and cannot run a query. Roles that do more
(`DATA_SCIENTIST`, `DATA_ENGINEER`, `ADMIN`) are for people who deploy or administer.

The same grant again (the same person or group, role or action, and object) is refused with 409,
and nothing is created. The message names the grant that already gives the access, for example
`Principal 'alice' already holds ANALYST on environment 'dev' through grant c913f5e7-…; nothing
was created.` To take the access away, revoke that one grant with `lakana grant revoke ID`.

In the web interface, an administrator does the same under **Settings → Access → Grants**: **Add
grant** asks who (a person or a group, whose name it suggests as you type; a click into the empty
field lists the first names), a role or a single
action, and where, and it asks for the
environment unless the grant is on the whole instance; the list's Who filter suggests the names
the same way. **Settings → Access → Groups** creates a
group and adds or removes its members; as you type a member's name, it suggests the people and
service accounts whose name contains it, and a name nobody has is named before you save. Both ask for a passkey touch before a change, and a scope
that an access file manages carries the "⌂ Git" mark and changes only through the file.

!!! note "Hide rows or columns before you give access"
    A grant on an environment covers every table in it, tables that are created later included.
    If some people must not see some rows or some values, create the
    [row filter](filter-rows.md) or the [column mask](mask-a-column.md) first, then the grant.

## Issue a token

A token belongs to one principal and carries the principal's access. Name it after the place it
will be used, so that you can tell tokens apart when you revoke one. The name may not hold a
control or format character or a line separator, nor start or end with a space (422), so no token
looks like another in `lakana token list`:

<!-- source: docs/examples/give-access/run.sh#token -->
```bash
lakana token issue alice alice-laptop
```

The secret is printed once and cannot be shown again; the two notices go to the error output: one
says so, one says whom to give the token to and what they type. Here the secret is shortened:

<!-- output: give-access#token -->
```text
Store this token now: it can't be shown again.
Give this token to alice over a trusted channel; they run `lakana login`.
Issued token a445f5d891704fbb (alice-laptop) for alice; it expires on 2027-02-27 18:43 UTC
Token: lakana_pat_a445f5d891704fbb_<secret>
```

Hand over three things: the token, the address of the instance (the URL that the person passes to
`lakana login`, such as `https://lakana.example.org`), and the name of the environment. Send the
token through a channel that you trust, such as the sharing function of a password manager or a
message that disappears, and not by e-mail or in a ticket. The address and the environment are not
secret. Never put the token in a file of a git repository.

In the web interface, an administrator sees everyone's live tokens under **Settings → Access →
Tokens**, filtered by owner (the field suggests names as you type), a person's page links to their
tokens, and each token can be revoked there. The
interface issues only one's own token: a service account's still comes from `lakana token issue`.

## What the new person types

The person signs in once. `lakana login` saves the address and the token in a profile on their
machine and uses them from then on. With `--token-stdin` it reads the token from its input, which
suits a script; without that option it asks for the token and hides what is typed.

<!-- source: docs/examples/give-access/run.sh#login -->
```bash
printf '%s\n' "$TOKEN" | lakana login --url "$URL" --env dev --token-stdin
```

`$URL` is the address of the instance and `$TOKEN` is the token they were given. `--env dev` makes
`dev` the default environment, so that no command needs `--env`.

<!-- output: give-access#login -->
```text
Logged in as alice (USER) at http://127.0.0.1:50899; saved profile 'default'
```

Then they check who they are and run a first query:

<!-- source: docs/examples/give-access/run.sh#first -->
```bash
lakana whoami
lakana sql "SELECT count(*) AS visits FROM silver.visits"
```

<!-- output: give-access#first -->
```text
┌──────────────────────┬───────┐
│ name                 │ alice │
│ type                 │ USER  │
│ task_token           │       │
│ ci_token             │       │
│ language             │       │
│ token_window_ends_at │       │
└──────────────────────┴───────┘
┏━━━━━━━━┓
┃ visits ┃
┡━━━━━━━━┩
│ 0      │
└────────┘
1 rows
```

The table `silver.visits` is one that this instance holds; use one of yours. If a command is
refused, the grant is missing or names another environment: look at the grants of the person, as
the next step shows.

## See who has access

List the principals, the grants of one person, who has access to the environment, and the tokens
of the person:

<!-- source: docs/examples/give-access/run.sh#who -->
```bash
lakana principal list
lakana grant list --principal alice
lakana grant list --env dev
lakana token list alice
```

The table of `grant list` names each grant's subject (`user alice`, `service ci-bot` or
`group analysts`) and shows its role. The `id` column is always shown whole, at any width: a long name
wraps onto more lines and other columns give way first. A line under the table gives the command
that revokes a grant. The names come with the answer, so listing costs one request. If an answer
has no name (a server older than your CLI, or a person or group deleted a moment ago), the table
shows the id there and a notice says so. A column that is empty for every grant is left out, and
when the terminal is too narrow a line under the table says which columns were left out;
`--output json` always has every field. `--env dev` lists who has access to one
environment, with their roles; `--kind INSTANCE` lists the grants on the whole instance, such as
the administrators' `ADMIN` role, which apply everywhere; without a filter `lakana grant list` shows every grant, newest
first, and a long list ends with the command that shows the next page. In `token list`,
`exceeds_policy` says whether a token lives longer than the instance now allows a new one, and the
columns `last_used_at` (about when a token was last used, empty when no use is recorded) and `expires_at` show on a wider terminal or
with `--output json`. To see what one person may do and through which
grant, read [Why may (or may not) someone do this?](why-may-someone-do-this.md). Every filter and
option is in [Grants, permissions, principals and groups](../reference/access.md).

<!-- output: give-access#who -->
```text
┏━━━━━━━┳━━━━━━┳━━━━━━━━━━━┳━━━━━━━━━━━━┓
┃ name  ┃ type ┃ is_active ┃ held_admin ┃
┡━━━━━━━╇━━━━━━╇━━━━━━━━━━━╇━━━━━━━━━━━━┩
│ alice │ USER │ True      │ False      │
│ admin │ USER │ True      │ True       │
└───────┴──────┴───────────┴────────────┘
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━┓
┃ id                                   ┃ subject    ┃ access  ┃ environment ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━┩
│ c913f5e7-8bf0-4b21-9630-46de66a0082d │ user alice │ ANALYST │ dev         │
└──────────────────────────────────────┴────────────┴─────────┴─────────────┘
Not shown: kind. Use --output json to see it.
Revoke it with: lakana grant revoke c913f5e7-8bf0-4b21-9630-46de66a0082d
┏━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━┓
┃ id                                   ┃ subject    ┃ access  ┃ environment ┃
┡━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━┩
│ c913f5e7-8bf0-4b21-9630-46de66a0082d │ user alice │ ANALYST │ dev         │
└──────────────────────────────────────┴────────────┴─────────┴─────────────┘
Not shown: kind. Use --output json to see it.
Revoke it with: lakana grant revoke c913f5e7-8bf0-4b21-9630-46de66a0082d
┏━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━┓
┃ key_id           ┃ name         ┃ owner ┃ exceeds_policy ┃
┡━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━┩
│ ddf35227ac47d492 │ alice-laptop │ alice │ False          │
└──────────────────┴──────────────┴───────┴────────────────┘
Not shown: revoked_at, created_at, last_used_at, expires_at. Use --output json to see them.
```

## Take access away

There are three commands, from the smallest step to the largest.

**One token** (a lost laptop): revoke it. The person's other tokens and their grants stay.

<!-- source: docs/examples/give-access/run.sh#revoke-token -->
```bash
lakana token revoke alice "$KEY_ID" --yes
```

<!-- output: give-access#revoke-token -->
```text
Revoked token 634fb88f45cabc42
```

`$KEY_ID` is the `key_id` that `token list` showed. `--yes` skips the question that the command
asks on a terminal; without a terminal the command refuses to run without it.

**One grant** (the person stays but may do less): revoke it. Their tokens still work, but they
identify a person who may do nothing until a new grant exists.

<!-- source: docs/examples/give-access/run.sh#revoke-grant -->
```bash
lakana grant revoke "$GRANT_ID" --yes
```

<!-- output: give-access#revoke-grant -->
```text
Revoked grant c913f5e7-8bf0-4b21-9630-46de66a0082d
```

`$GRANT_ID` is the `id` that `grant list` showed.

**The whole person** (they leave): deactivate the principal. Every token of theirs stops working.
The principal and its grants stay on record, and `grant list` still shows them; revoke the grants
too if you want the list to show only people who have access.

<!-- source: docs/examples/give-access/run.sh#deactivate -->
```bash
lakana principal deactivate alice --yes
```

<!-- output: give-access#deactivate -->
```text
Deactivated principal alice
```

The saved profile stays on the person's machine, but its token no longer works; they can remove it
with `lakana logout`.

In the web interface, an administrator opens the person (or service account) under **Settings →
Access → People** and chooses **Deactivate** at the end of the page. The dialog says what ends:
every browser session of theirs, their personal API tokens and the task tokens made with them,
the runs that act as them, and their open sign-in links, as well as the invites and recovery
links they issued. Their grants, group memberships and audit entries stay on record. Type the name
exactly, then touch your passkey; a name that holds a hidden character is typed as the dialog
shows it, with the character written as its code (such as `U+202E`). Deactivating cannot be undone in this release: nobody can reactivate the account, and
its name stays taken. The server refuses to deactivate the last active administrator, and the
dialog shows its sentence: give another person the `ADMIN` role on the instance first.
Deactivating your own account signs you out at once. A service account of an instance that an
access file manages is deactivated through the file: remove it from `service_accounts` and apply
the file. Its page names the file and shows the command for an emergency instead of the button.

## Where next

- [Why may (or may not) someone do this?](why-may-someone-do-this.md) shows what a person may
  do on an object, and through which grant, role or group.
- [Show some people only some rows](filter-rows.md) and
  [Mask a column for some people](mask-a-column.md) narrow what a person with a grant sees.
- [Deploying with Compose](deploy-with-compose.md#revoking-the-bootstrap-credential) replaces the
  bootstrap administrator with a named one: the same commands, with the role `ADMIN` on the
  instance.
