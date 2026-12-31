# Grants, permissions, principals and groups

The lists that show who has access, and the answer to "what may this principal do here, and
through which grant": who may read each, the filters, the order, the fields, the commands, the SDK
and the routes. For the steps, see [Give a second person access](../how-to/give-a-second-person-access.md)
and [Why may (or may not) someone do this?](../how-to/why-may-someone-do-this.md).

## Access in a file

To keep who has access in a file in git, write it with `lakana access export` and read what it would
change with `lakana access plan`. The format, the commands and the errors are on [The access
file](access-file.md). Once a file manages a scope, grants, groups, service accounts and policies
there are changed through the file: the commands that change them are refused with `409`, unless an
instance administrator overrides it ([Changes outside the file](access-file.md#changes-outside-the-file)).

## Who may read what

| What | Command | Route | Needs |
|---|---|---|---|
| Grants | `lakana grant list` | `GET /api/v1/grants` | the `ADMIN` role on the instance |
| A principal's permissions | `lakana access explain` | `GET /api/v1/principals/{name}/permissions` | nothing, about yourself; the `ADMIN` role on the instance, about anyone else |
| The grants a principal holds, directly and through groups | `lakana access grants [NAME]` | `GET /api/v1/principals/{name}/grants` | nothing, about yourself, with a personal token or a browser session; the `ADMIN` role on the instance, about anyone else |
| Tokens of a principal | `lakana token list [NAME]` | `GET /api/v1/principals/{name}/tokens` | nothing, about yourself, with a personal token or a browser session; the `ADMIN` role on the instance, about anyone else |
| Every owner's live tokens | `lakana token list --every-owner` | `GET /api/v1/tokens` | the `ADMIN` role on the instance |
| Principals | `lakana principal list` | `GET /api/v1/principals` | `MANAGE_PRINCIPAL` on the instance |
| Groups | `lakana group list` | `GET /api/v1/groups` | the `ADMIN` role on the instance |
| What the instance used, per environment, repository, asset and table ([Usage records](usage.md)) | `lakana usage list` | `GET /api/v1/usage` | the `ADMIN` role on the instance, with a personal token or a browser session |

A refusal of these reads is `403` and is recorded in the audit log.

## Grants

Without a filter the list has every active grant. Every filter narrows it; filters combine with
AND.

| Filter | Option and parameter | Values |
|---|---|---|
| Principal | `--principal`, `principal_name` | the grants made to this principal; not those it has through a group (`access explain` shows those) |
| Group | `--group`, `group_name` | the grants made to this group; at most one of principal and group |
| Action | `--action`, `action` | the grants that give this action, in any letter case: a grant of the action itself, or of a role that carries it |
| Object | `--env`, `--namespace`, `--table`; `environment`, `namespace`, `table` | the grants on exactly this object: a table (all three), a namespace (environment and namespace) or an environment (environment alone). Grants on an object that contains it are not listed |
| Kind | `--kind`, `kind` | the grants on every object of one kind, in any letter case: `INSTANCE` (the grants on the whole instance, such as the `ADMIN` role, which apply to every environment, namespace and table), `ENVIRONMENT`, `NAMESPACE` or `TABLE`. With an object filter it must be that object's kind. The filter needs a server of this release or later: an older server ignores `kind` and answers with all grants |

The order is the time a grant was made, newest first; equal times by id. `--limit` and `--cursor`
page through the list as they do for the [runs, queries and deploys lists](lists.md#paging): 1 to
1,000 grants per page, 100 by default, and the cursor of the next page in `next_cursor`. The cursor of one list is refused by every other list.

## Permissions

The answer for one principal and one object, one entry per action that applies to an object of
that kind. `allowed` is the answer of the check the server makes when the principal tries, so it
cannot differ from what a route decides.

| Object | `--scope` | Parameters | Actions |
|---|---|---|---|
| The instance | left out | none | `MANAGE_ENVIRONMENT` (creating one), `MANAGE_PRINCIPAL`, `MANAGE_GROUP`, `MANAGE_TOKEN`, `MINT_TASK_TOKEN`, `MANAGE_GRANT`, `MANAGE_POLICY`, `READ_AUDIT_LOG`, `READ_QUERY_TEXT`, `MANAGE_REPOSITORY`, `MANAGE_PACKAGE_INDEX` |
| An environment | `dev` | `environment` | `READ_ENVIRONMENT`, `READ_NAMESPACE`, `SUBMIT_QUERY`, `MANAGE_ENVIRONMENT`, `MANAGE_SECRET`, `MANAGE_CONNECTION`, `DEPLOY`, `RUN` |
| A namespace | `dev/gold.sales` | `environment`, `namespace` | `READ_NAMESPACE`, `CREATE_NAMESPACE`, `MANAGE_NAMESPACE`, `DROP_NAMESPACE`, `CREATE_TABLE` |
| A table | `dev/gold.sales/orders` | `environment`, `namespace`, `table` | `READ_TABLE`, `WRITE_TABLE`, `CREATE_TABLE`, `DROP_TABLE`, `MAINTAIN_TABLE` |

The namespace is dotted, as everywhere else. A namespace needs its environment and a table its
namespace (`422` otherwise).

The fields of the answer (`--output json` prints them as they are):

| Field | Meaning |
|---|---|
| `principal` | the principal's name |
| `active` | whether it may sign in |
| `scope` | the object: `kind` (`INSTANCE`, `ENVIRONMENT`, `NAMESPACE`, `TABLE`), `environment`, `namespace`, `table` |
| `permissions` | one entry per action, in the order of the table above |
| `permissions[].action` | the action |
| `permissions[].allowed` | `true` or `false` |
| `permissions[].via` | the grants that give it, oldest first; empty when refused |
| `permissions[].via[].kind` | `role` (a role granted to the principal), `grant` (the action granted to it alone) or `group` (either, granted to a group it is a member of) |
| `permissions[].via[].grant_id` | the grant's id, as `lakana grant revoke` takes it |
| `permissions[].via[].group` | the group's name, for `group` |
| `permissions[].via[].role` | the role, or `null` for a single action |
| `permissions[].via[].scope` | what the grant is on: the object asked about, or one that contains it |
| `permissions[].reason` | why it is refused, or `null` |
| `note` | for a deactivated principal: its tokens no longer work, so it can do none of this; the answers show what its grants would allow |

What the answer takes into account:

- **Grants on a containing object.** A grant on the instance covers everything; one on an
  environment covers its namespaces and tables; one on a namespace covers the namespaces inside
  it and their tables.
- **`MANAGE_GRANT`, `MANAGE_GROUP` and `MANAGE_TOKEN`** need the `ADMIN` role on the instance.
  A grant of one of them as a single action has no effect, so the action shows as refused with
  the reason `... needs the ADMIN role on the instance`, and `via` names only the role.
- **`READ_QUERY_TEXT`** is in no role, `ADMIN` included, so an administrator sees it refused
  until it is granted as a single action on the instance
  (`lakana grant create --kind INSTANCE --principal NAME --action READ_QUERY_TEXT`). It covers
  query text and column values in other people's audit events (the SQL text of a query, the
  watermark of an incremental write), which otherwise show as a SHA-256 and length (query
  text) or as `{"hidden": true}` (a watermark)
  ([Other people's query text and column values](lists.md#other-peoples-query-text-and-column-values-in-the-audit-log)).
- **`MANAGE_CONNECTION`** creates, changes and deletes the connections of an environment (the
  source systems its assets read); reading them needs only `READ_ENVIRONMENT`. The roles
  `DATA_ENGINEER` and `ADMIN` carry it. It may give a connection a new secret or keep the one
  bound to it; naming any other secret also needs `MANAGE_SECRET`, which only `ADMIN` carries. So
  does changing, on a connection that has a secret, its address or how the secret is sent (TLS
  weakened, CA certificate, `auth`, `api_key_in`), unless the same change gives a new secret.
  A task's token never has it.
- **`MINT_TASK_TOKEN`** is the right to mint a task token for oneself. Minting one for another
  principal needs the `ADMIN` role on the instance too.
- **`lakana access grants [NAME]`** lists the live grants a principal holds, newest first: those
  made to it and those of every group it belongs to now, one row each, with the columns `group`,
  `role`, `action`, `kind`, `environment`, `namespace`, `table` and `granted_at`. `group` is the
  name of the group the grant comes through, and empty for a grant made to the principal itself;
  a revoked grant, or one of a group the principal has left, is not listed. Without a name it asks
  about you. The list says nothing about anyone else: not who made a grant, not an id.
- **Task tokens** may not ask, not even about their own principal: a task's token can do less
  than its principal, and the answer is about the principal's grants.
- **An object that does not exist** is `404` for an administrator. A principal asking about
  itself gets the answer for an object that no grant names, so the answer never tells it whether
  something exists. A principal that does not exist is `404` for an administrator and `403` for
  everyone else, the same answer as for one that exists.

### What only an administrator may do, whatever else you hold

Some changes need the `ADMIN` role on the instance because of what they concern, also for someone
who holds the action. The role may come directly or through a group; a task or CI token never has it.

| Change | Action that otherwise allows it | When it needs `ADMIN` | Code of the `403` |
|---|---|---|---|
| Revoke a row filter or column mask | `MANAGE_POLICY` | it applies to you, directly or through a group | `policy_applies_to_you` |
| Drop or rebuild a table | `DROP_TABLE` | a row filter or column mask on it applies to you: the drop would take it away | `policy_applies_to_you` |
| Delete an environment | `MANAGE_ENVIRONMENT` | a row filter or column mask in it applies to you | `policy_applies_to_you` |
| Set or shorten the retention of a table | `DROP_TABLE`, or being its owner | a row filter or column mask on it applies to you: the retention would let the table go with it | `policy_applies_to_you` |
| Set or shorten the retention of an environment | `MANAGE_ENVIRONMENT` | a row filter or column mask on a table without a retention of its own applies to you | `policy_applies_to_you` |
| End the protection of an environment | `MANAGE_ENVIRONMENT` on the instance | a retention there would let go of a table with a row filter or column mask that applies to you | `policy_applies_to_you` |
| Create a row filter or column mask | `MANAGE_POLICY` | it applies to you and its expression reads a column that is masked for you (a second mask on that same column needs nothing more) | `policy_reads_masked_column` |
| Deactivate a principal | `MANAGE_PRINCIPAL` | it is an administrator | `admin_deactivation_needs_admin` |
| Bind the service account that runs write as | `MANAGE_ENVIRONMENT` | the account is an administrator | `admin_binding_needs_admin` |
| Change a repository's URL, default ref or known hosts | `MANAGE_REPOSITORY` | runs of one of its deployments write as an administrator's service account | `admin_binding_needs_admin` |

Each refusal is in the audit log as `AUTHORIZATION_DENIED` with the code as its `reason`. Any other
row filter or column mask for yourself needs `MANAGE_POLICY` alone, and clearing a binding
`MANAGE_ENVIRONMENT` alone. A drop or a retention is judged by the policies there are at that
moment: one that is being created at the same time counts, or finds the table gone (`404`).

A retention is shorter when it has fewer days than the one that applies now, when its fixed day is
earlier, or when a fixed day replaces a number of days (use no longer moves it). Setting one where
none applies counts too. A longer one, `--never`, turning an environment's off and the value that is
already there need nothing more. A retention that was set before the policy existed stays in force: an
administrator who adds a policy to such a table can keep the table with `lakana table retention
NAMESPACE.TABLE --never`.

The permissions of a principal (`lakana access explain`) do not show these cases: they answer for the
action, and whether an administrator is needed depends on what the change concerns.

A column mask waits for the policy that reads its column. If someone the mask is for has made a row
filter or column mask for themselves that reads the column, creating the mask answers `409` with the
code `mask_read_by_policy` and names that policy, for an administrator and for an access file too.
If the policy is still needed, an administrator first creates the same one again, then revokes the old
one, and then creates the mask, so that nobody sees more in between. Where an access file manages the
environment, make that replacement with `--override-managed --reason`, then apply the file with the mask.

If the policy is not needed any more, revoke it and create the mask. An access file cannot do both in
one apply, because it adds before it removes: apply a file without the policy first, then one with the
mask.

A policy that someone else made for them, or that an administrator made, does not stand in the way: a
filter may use a column its readers never see.

**What a person or service account that a policy names cannot do itself**, and what to do
instead:

| What stops | What to do instead |
|---|---|
| Dropping or rebuilding that table, also as its owner | Ask an administrator to do it, or to revoke the policy first. |
| Setting or shortening that table's retention, also as its owner, or its environment's | Ask an administrator to do it. A longer retention, or none, you set yourself. |
| Ending the protection of the environment the table is in, while a retention applies to the table | Turn that retention off first (`lakana table retention --never`, `lakana env retention --off`), or ask an administrator. |
| Deleting the environment the table is in | Ask an administrator to do it, or to revoke the policy first. |
| A clean-up job whose account the policy reaches, for example through a group of everyone | Make the policy for a group without the clean-up account, or take the account out of the group. |
| Correcting a mask or filter on yourself, as a policy manager | An administrator creates the new one and revokes the old one. |
| Any of these with an administrator's task or CI token | Use a personal token of the administrator, or their session. |

One administrator always remains: of two changes at the same moment that would together remove the
last two, the second gets `409`.

## Principals and groups

`--search` (`q`) lists the principals or groups whose name contains the text, in any letter case;
`%` and `_` match only themselves. A blank search lists all. The order is the time a principal
or group was created, newest first; equal times by id. `--limit` and `--cursor` page as for the
grants.

A principal (`lakana principal list` and `show`, `lakana group members`, and their routes) has
these fields:

| Field | Meaning |
|---|---|
| `name` | the principal's name |
| `type` | `USER` (a person) or `SERVICE_ACCOUNT` |
| `is_active` | `false` once it is deactivated |
| `held_admin` | whether it holds the `ADMIN` role on the instance now or has ever held it, directly or through a group. Only the server operator can recover such a person ([Lost your passkey](../how-to/lost-your-passkey.md)); taking the role away does not change that. Shown only to an administrator: anyone else, such as someone granted only `MANAGE_PRINCIPAL`, gets `null` (an empty cell) |

The REST answer also has `picture`, the etag of the profile picture, which the web interface shows.

## Tokens

A personal token signs in as one principal and has exactly that principal's rights, never more.
Deactivating the principal stops every token it has.

| What | Who may |
|---|---|
| List a principal's tokens, revoke one | the principal itself, with a personal token or a browser session (no passkey touch is asked, since revoking removes access); an administrator for anyone |
| Create a token for yourself | only from a browser session, after a passkey touch in the last 15 minutes |
| Create a token for anyone else | an administrator |

No token (personal, task or CI) of a non-administrator can create a personal
token, so a stolen token cannot mint a replacement. The refusal of a personal token is `403`, reads
"A token cannot create a token. Create your own token in the web interface, under your name,
after touching your passkey; or ask an administrator: lakana token issue NAME LABEL" and is recorded in the audit log; a task or CI token gets the
authorization's own refusal. An
administrator may still create tokens with a token, as `lakana token issue` does. About someone
else's tokens, anyone who is not an administrator gets the same `403` whether or not that person
exists. A task or CI token has no say over its owner's tokens.

A listed token says its `owner`, `name`, `key_id`, `created_at`, `last_used_at`
(accurate to about a minute; empty when no use is recorded), `expires_at` (empty
for a token that never expires) and `revoked_at` (empty while it is not revoked), and never its
value. A principal's own list holds its revoked and expired tokens too, so they can be told apart.
A deactivated owner's unrevoked tokens still appear in `--every-owner`, but no longer sign in.

`last_used_at` is a hint, not proof. On a local instance a use can go unrecorded while the other
process holds the database, so the field can be empty or old for a token that was used. To see
whether and when a token was used, read the audit log: `lakana --output json audit list
--event-type AUTHENTICATION_SUCCEEDED` names the token of each sign-in in `detail.key_id`, once per
token every 15 minutes unless the operator changed that ([what the log leaves
out](../how-to/export-and-keep-the-audit-log.md)). It does not say from where a token was used. If you
see a use that its owner cannot explain, revoke the token.

### Expiry of personal tokens

Every new personal or service-account token expires. Without a choice it works 90 days, or the
instance's maximum when an administrator set a shorter one; `lakana token issue NAME LABEL
--expires-in 30d` (`expires_in_days` over REST, **Expires** in the web interface) chooses another
number of days, up to the maximum for the owner's kind:

| Instance setting | Default | Range | Where |
|---|---|---|---|
| Longest lifetime of a person's new token | 90 days | 1 to 365 days | `person_token_max_days`; shorter also `lakana sign-in settings --token-max-days DAYS` |
| Longest lifetime of a service account's new token | 90 days | 1 to 365 days | `service_account_token_max_days`; shorter also `--service-account-token-max-days DAYS` |
| Allow tokens that never expire | off | on or off | `allow_no_expiry`; off also `--no-tokens-without-expiry` |

They are instance settings in the database, changed by an administrator in **Settings → Sign-in**,
**API tokens**, or with `PATCH /api/v1/settings/sign-in` (a value outside the range is `422` naming
it), and recorded in the audit log (`SIGN_IN_SETTINGS_CHANGED`). **Widening them needs the web
interface:** a longer maximum, or allowing tokens that never expire, is accepted only from a
browser session with a passkey touch in the last 15 minutes. A token, an administrator's included,
gets `403` "Only the web interface can widen the token policy … change it under Settings → Sign-in,
API tokens", recorded as `AUTHORIZATION_DENIED` (`operation: widen_token_policy`). So a token
itself never widens the policy: every widening comes from a browser session with a fresh passkey
touch, and is in the audit log. (A stolen administrator's token can still invite a new person,
make them an administrator and let them register a passkey, but that is lasting access of its own,
and each step is in the audit log too.) Narrowing works with a token too, with
`lakana sign-in settings`. An
expiry past the maximum is refused with `422`, for example "Tokens of people may live at most 90
days on this instance (asked for 120 days)"; so is a token that never expires
(`--expires-in never`, `no_expiry`) while the instance does not allow one. Where it is allowed, each
such token is recorded as `PAT_ISSUED` with `no_expiry: true`. A change applies to tokens issued
afterwards; tokens already issued keep their expiry.

A listed token also says `exceeds_policy`: whether it still works and lives longer than the
settings would let a new one (no expiry, or more days from its creation than the maximum). Such a
token keeps working until it ends; the web interface marks it **Exceeds policy**. Replace it with a
new one and revoke it. The operator's bootstrap token is outside these rules and never expires.

Seven days before a token of yours expires, the web interface shows a notice above every page and
`lakana whoami` prints one (`expiring_tokens` of `GET /api/v1/whoami`). An expired token answers
`401` everywhere, the Iceberg REST catalog too, with its date and the next step: "This personal
access token expired on 2026-11-01 08:30 UTC. Issue a new one with `lakana token issue` ...".

`lakana token list` without a name lists your own tokens. `lakana token list --every-owner` is for an
administrator: it lists the live tokens (neither revoked nor expired) of every owner, newest
first, with an owner column, and prints the command for the next page when there is one;
`--limit` and `--cursor` page it, and a name together with `--every-owner` is refused. An unknown owner
is `404`; a person, or a task or CI token, gets `403`.

### Task tokens

`lakana task-token list` is for an administrator: it lists the task tokens that are neither revoked
nor expired, newest first, across every environment unless `--env` names one. An environment no
token names gives an empty list, not an error. A listed task token says its `key_id`, `principal`,
`environment`, `asset_scope`, `issued_at` and `expires_at`, and for a token a worker minted for a
task, the `run_id`, `job` and `asset` (all empty for a token minted over REST). It never says the
token's value. `--limit` and `--cursor` page it, as with `token list --every-owner`. Anyone who is not an
administrator, and a task or CI token, gets `403`.

A task token is minted only for an environment that exists. For one that does not, `lakana
task-token mint` gets `404`, and the same for one in which you hold nothing.

An administrator may revoke any task token from the web interface, under Access, Tokens. A person
may revoke only a task token minted for themselves over REST, as before. Minting stays with
`lakana task-token mint`: a browser is refused (`403`, `token_only_route`), so no task token is ever
shown in the interface.

A task token minted with a personal token works only while that personal token does. Revoking
the personal token revokes its task tokens too (each gets a `TASK_TOKEN_REVOKED` event with
`reason` `pat_revoked`). Once the personal token expires, or its owner is deactivated, its task
tokens get `401` and are no longer listed. A task token minted before this rule was added lasts
until its own `expires_at`.

When the first administrator is restored at start-up (bootstrap recovery), each earlier personal
token of the bootstrap principal that it revokes gets a `PAT_REVOKED` event, with `source`
`bootstrap_recovery` in its detail, recorded before the `TASK_TOKEN_REVOKED` events of that
token's task tokens.

## Refusals

| Cause | Answer |
|---|---|
| `principal_name` and `group_name` together | `422`; a grant is made to one or the other |
| a `kind` that is not one of the four, or not the kind of the object given | `422`; the message names the kinds, or the two levels |
| a namespace without its environment, a table without its namespace | `422`; the message names what is missing |
| an unknown action | `422`; the message lists the actions |
| `READ_QUERY_TEXT` granted on an environment, a namespace or a table | `422`; it is given on the instance only, and the message shows the command |
| a `limit` outside 1 to 1,000, a cursor that was not issued or came from another list | `422` |
| a caller without the right in "Who may read what" | `403`, audited |
| an unknown principal, group, environment, namespace or table, for an administrator | `404` |
| an unknown principal, for anyone else | `403`, audited |
| a grant the principal or group already holds: the same role or action on the same object | `409`; the message names that grant's id, and nothing is created |
| a change in a scope an access file manages | `409`; the message names the scope and the next step, and `--override-managed --reason` overrides it ([The access file](access-file.md#the-override)) |

## SDK and REST

| What | SDK | Route |
|---|---|---|
| Grants | `client.grants.list(...)` one page; `client.grants.iter(...)` every grant | `GET /api/v1/grants?principal_name=&group_name=&action=&environment=&namespace=&table=&limit=&cursor=` |
| Permissions | `client.principals.permissions(name, environment=, namespace=, table=)` | `GET /api/v1/principals/{name}/permissions?environment=&namespace=&table=` |
| Grants a principal holds | `client.principals.grants(name)` | `GET /api/v1/principals/{name}/grants` |
| Principals | `client.principals.list(search=)`, `iter` | `GET /api/v1/principals?q=&limit=&cursor=` |
| Groups | `client.groups.list(search=)`, `iter` | `GET /api/v1/groups?q=&limit=&cursor=` |
| Every owner's live tokens | `client.tokens.list()`, `iter` | `GET /api/v1/tokens?owner=&limit=&cursor=` |

The lists answer `{"items": [...], "next_cursor": ...}` ([Paging](lists.md#paging)). The
permissions route has the same two fields, with the entries in `items`, beside `principal`,
`active`, `scope` and `note`.

```python
import lakana

client = lakana.Client()
answer = client.principals.permissions("alice", environment="dev", namespace="silver")
for permission in answer.permissions:
    print(permission.action, permission.allowed, [via.grant_id for via in permission.via])
for grant in client.grants.iter(action="READ_TABLE"):
    who = grant.principal.name if grant.principal else grant.group
    print(grant.id, who, grant.role or grant.action)
```

A grant, a row filter and a column mask carry the name of who they are for. `principal` is
`{id, name, principal_type}` (`principal_type` is `user` or `service`) for a principal and `null`
for a group; `group` is the group's name and `null` for a principal. The ids `principal_id` and
`group_id` stay. The names are read in one query for the whole answer, and only a caller who may
list the grants (an administrator) or the row filters and column masks (`MANAGE_POLICY`) sees
them. A person or group deleted since answers `null`. A server before this release sends none:
the SDK leaves both `None`.
