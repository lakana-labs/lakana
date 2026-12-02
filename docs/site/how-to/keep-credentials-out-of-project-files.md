# Keep credentials out of project files

A password, token or key typed into a project file is stored with every version Lakana deploys,
and anyone who may read the file in git, or see it in Lakana, may read it. Lakana checks the files
of every deploy for something that looks like a credential, using the rules of
[gitleaks](https://github.com/gitleaks/gitleaks), and tells you about each one. This page says what
it checks, what it does with a match, and what to do about one.

## What a deploy checks

Every deploy and dry run checks the project files it reads: `lakana.yaml`, `pyproject.toml` and
every file under `assets/`, `checks/`, `translations/` and `glossary/`. Each match names the file,
the line and the rule that matched, such as `aws-access-token` or `generic-api-key`. Lakana uses
gitleaks' own default rules (release 8.30.1) and adds one rule of its own, `url-credentials`, for a
URL with a password in it, such as a database connection string
`postgresql://user:password@host/db`, which none of gitleaks' rules finds. The password must be at
least 8 characters long and look random: its Shannon entropy, gitleaks' measure, must be above 3
bits per character (eight different characters give exactly 3). A placeholder in its place is no
match: `${PASSWORD}`, `$PASSWORD`, `{{ password }}`, `<password>`, a run of `*`, `x` or `.`, and the
words password, changeme, secret and example. A file larger than 1 MiB is too large to scan, and one that is not UTF-8 text is not
checked; the deploy says so. The patterns run on RE2, whose time grows only with the length of a
file, so no file can make a deploy's check slow.

## What happens with a match

By default the deploy goes ahead and warns: `lakana deploy` prints one warning per line, with the
file, the line and the rule, and the deploy's record keeps them (`lakana deploys show ID`). An
environment can refuse such a deploy instead, with `secrets_scan: block` in its override; the
deploy then fails and names every line. `lakana init` writes this for `prod`:

```yaml
environments:
  prod:
    secrets_scan: block
```

Either way, Lakana does not show the value. Wherever it shows a stored file or a text that comes
from one (a table's **Defined in** in the web interface, `lakana table definition --show`, a
project version's SQL, its `lakana.yaml` values and asset metadata, a table's description and
column texts, a view's SQL), the matched value reads `••••` and a note says why; the rest of the
line stays as it is, and another place where the same word appears is not touched. The deploy
stores where each value is, so showing a text runs no pattern (a view's SQL, which the catalog
keeps apart, is checked once, the first time it is shown). The stored file itself stays
exactly as it was deployed.

## Move the credential into a secret

1. Rotate the credential where it was issued: it was in git, so treat it as known.
2. Store the new value as a secret of the environment: `lakana secret create NAME --env ENV
   --values-stdin` ([Manage secrets](manage-secrets.md)).
3. Name the secret where the value was. A source system is a
   [connection](../reference/connections.md), whose secret a task reads at run time; a webhook is
   a secret too ([Get told when a job fails](get-told-when-a-job-fails.md#create-the-secret)).
4. Remove the value from the file, commit and deploy.

## When a match is no credential

A test fixture, an example key or a hash can look like a credential. Two ways say so:

- **One line:** end the line with a comment in the file's own syntax that says
  `lakana: not-a-secret`: `-- lakana: not-a-secret` in SQL, `# lakana: not-a-secret` in Python,
  YAML and TOML.
- **Whole files:** list them under `secrets_scan: allow:` in `lakana.yaml`, as paths or patterns
  from the repository's root. It takes paths only, never a pattern of values: a value pattern
  written in the repository could excuse any credential that matches it, and it would have to be
  run on every text, where a path is compared once per file. `*` matches within one folder, `?` one character, `**` any depth,
  and a path that ends with `/` names a folder and everything in it.

```yaml
secrets_scan:
  allow:
    - assets/examples/          # every file under assets/examples/
    - checks/**/fixture_*.sql   # fixture files at any depth under checks/
environments:
  prod:
    secrets_scan: block         # the allow list above applies here too
```

An excused match is recorded with the deploy, with why it was excused, but it neither warns, nor
is refused, nor is hidden. The full form of the setting is in
[`lakana.yaml`](../reference/lakana-yaml.md#secrets_scan).

## Versions deployed before this check

The first start of a worker after the upgrade to the release with this check scans every project
version stored before, once, in the background ([Upgrade notes](../explanation/upgrades.md)).
Nothing is refused or changed in storage. Until a version is scanned, Lakana does not show its
files' texts ("Lakana has not yet checked this file for credentials"); after, it hides each
matched value the same way, and lists each line under **Needs your attention** on Home, with the
file, the line, the rule and the commit, to everyone who may read its environment. The worker's
log has a line with the code `credential_stored` for each ([Log events](../reference/log-events.md)).
Rotate each of these credentials: it has been stored since that deploy.

## Mark a credential rotated

A row stays until someone who may manage the environment says the credential was rotated. Rotate
it where it was issued first, then:

- in the web interface, press **I rotated it** on its row of **Needs your attention**;
- or with the command line: `lakana stored-credential list --env prod` lists them with their
  ids, and `lakana stored-credential rotated ID --env prod` marks one.

The row goes away for everyone, and the audit log records `CREDENTIAL_ROTATED` with who marked it.
Marking changes nothing in storage. If the scan later finds the same line in another stored
version, it is listed again. The REST routes are
[`GET …/stored-credentials`](../reference/rest/deploys.md) and `POST
…/stored-credentials/{id}/rotated`.
