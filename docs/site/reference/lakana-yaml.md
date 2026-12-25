# `lakana.yaml`

The project file at the root of the repository: the defaults, the requirements, the jobs and the
per-environment overrides. The steps that use it are in [Projects and deploys](../how-to/projects.md).


```yaml
version: 1                   # the format of this file, see "version"
repo: analytics              # lets the CLI omit the repository name
python: "3.12"               # the Python of your Python assets, see "The Python of your tasks"
defaults:                    # applied to every asset unless its front-matter overrides
  owner: data-eng
  materialize: table
  retries: 2                 # run policy, see "Retries and timeouts"
  retry_delay: 30s
  timeout: 10m
requirements:
  fields: [description, owner]   # each asset must have them, from front-matter or defaults
  column_docs: false             # true: every column of an explicit SELECT documented
checks:                      # see "The default of the checks"
  on_failure: warn           # block or warn; each check may state its own
health:                      # see "Health"
  volume: block              # warn (the default), block or off, per signal
secrets_scan:                # see "secrets_scan"
  allow: [assets/examples/]  # files whose matches are no credentials
models:                      # see "models"
  skops_trusted: [analytics.transformers.Clip]
jobs:                        # see "Jobs"
  daily_gold:
    select: ["gold.*"]
    schedule: { cron: "0 6 * * *", timezone: Europe/Berlin }
    notify: { webhook: team-alerts, format: slack }   # see "Notify a webhook"
environments:                # per-environment overrides, deep-merged over the base
  prod:
    requirements: { column_docs: true }
    defaults: { retries: 4, timeout: 15m }
    checks: { on_failure: block }
    secrets_scan: block      # refuse a deploy with a line that looks like a credential
  dev:
    jobs:
      daily_gold: { schedule: null }   # no schedule in dev
```

Unknown keys are errors, and so is a key written twice: a file `lakana init` made already has
`environments:` (with `secrets_scan: block` for `prod`), so add an environment's overrides to it
rather than a second `environments:`. An override for an environment that does not exist is
allowed.

A refusal of `lakana.yaml` is shown in the failed deploy's error to everyone who may read the
environment, with two exceptions ([Pointers](models.md#pointers) has the rule): one that names a
model, at its pointers or A/B test, is shown only to you and to the model's readers; one that may
quote another name is shown only to you.

## `version`

`version:` names the format of this file. `1` is the only one, and a file without the key is read
as `1`. `lakana init` writes it. A later Lakana may bring a second format; the number then tells an
older one that it cannot read the file.

| Mistake | Message |
|---|---|
| `version: "1"`, `true` or `1.0` | ``version: must be the number 1, without quotes: write `version: 1`.`` |
| `version: 2` | ``version: this Lakana reads version 1 of the file's format, not 2; update Lakana, or write the file for version 1 and `version: 1`.`` |

A wrong version is the only problem a deploy then reports, since it cannot judge the rest. An
environment's override cannot set the key, and the headers of assets and checks have none.

`properties:` was accepted before 0.26.0 and did nothing. It is refused now; keep such a note as a
`#` comment.

## The Python of your tasks

`python:` chooses the Python your Python assets run on, when the worker runs tasks in containers.
Write it in quotes: YAML reads `3.10` as the
number 3.1.

```yaml
python: "3.12"
```

Without it, tasks run on the worker's own Python. It applies to every environment: an
`environments:` override cannot change it. `requires-python` in `pyproject.toml` must admit the
version's first release (`>=3.12`, or `==3.12.*`). A worker that runs tasks without containers
(`LAKANA_RUN__RUNNER=local`, local mode) refuses a project that names another Python than its own.

## `main_language` and `translations`

`main_language:` names the language your asset headers (descriptions, labels, columns) are
written in. `translations.require` lists languages in which every header text must also have a
translation. Both are optional.

```yaml
main_language: de          # the language of the asset headers
translations:
  require: [fr]            # optional: refuse a deploy with a gap in French
```

- Without `main_language:`, your texts are in the instance's main language, the server setting
  `LAKANA_MAIN_LANGUAGE` (default `en`).
- A project that ships a `translations/` folder or a non-empty `require` must declare
  `main_language:`. A later change of the server setting would otherwise silently relabel every
  header text.
- Both keys apply to the whole project: an `environments:` override cannot set them.
- `translations.require` is empty by default: a text without a translation shows in the main
  language. The files themselves, coverage and strict mode are described in
  [Translations](translations.md).
- A language is a tag of the form language, optional script, optional region (BCP 47), written
  `en`, `de`, `fr-CH` or `zh-Hant`: lower case for the language, Title case for the script, upper
  case for the region.

What a deploy says when the file is wrong:

| Mistake | Message |
|---|---|
| A tag that is no tag | ``main_language: `English` is not a language tag Lakana takes: a language, then optionally a script and a region (BCP 47), such as en, de, fr-CH or zh-Hant`` |
| A tag in the wrong case | ``main_language: `DE-ch` is written `de-CH`; use that spelling`` |
| A bad tag in `require` | the same two texts, with `translations.require.0:` as the field |
| A language listed twice | ``translations.require: lists `fr` twice`` |
| The main language in `require` | ``translations.require: `de` is the main language, whose texts are the asset headers; remove it from the list`` |
| `require` without `main_language:` | ``a project with translations must say which language its asset headers are written in; add `main_language:` with that language, such as `main_language: en`, to lakana.yaml`` |

## `layers`

`layers:` writes down how data may flow between the medallion layers, and every deploy and dry
run checks every asset against it. The layers are fixed: `bronze`, `silver` and `gold`, the
top-level namespaces every table lives under. A table's layer is the first part of its name
(`gold.sales.daily` is in gold). Without `layers:`, a project deploys without layer rules.

This is the medallion default; paste it and change what your team decides otherwise:

```yaml
layers:
  bronze:
    reads: []                                # bronze reads only sources
    write: [append, merge]
    kinds: none
  silver:
    reads: [bronze, silver]
    write: [replace, append, merge, view]
    kinds: [staging]
  gold:
    reads: [silver, gold]
    write: [replace, append, merge, history, view]
    kinds: [fact, dimension, wide, feature]
```

| Rule | Lists | Meaning |
|---|---|---|
| `reads` | layers: `bronze`, `silver`, `gold` | The layers an asset of this layer may read: its SQL, its Python inputs and its `references:` targets. A layer reads itself only when it lists itself. A table outside the three layers (a raw-zone table, a catalog artifact) or a connection is a **source**, and only bronze reads sources. `reads: []` means "sources only" for bronze and "nothing" for silver and gold. |
| `write` | `replace`, `append`, `merge`, `history`, `view` | The ways its assets may store their result. `materialize: view` counts as `view`; an asset that says nothing is `replace`. `write: []` means the project builds no asset in this layer, not even an artifact. |
| `kinds` | `none`, or `fact`, `dimension`, `wide`, `staging`, `feature` | `none`: no asset of the layer declares `kind:`. A list: every asset declares one of them. There is no `any`. |

- Once `layers:` is there, all three layers and all three rules are required: a rule you did not
  write is a rule nobody decided.
- `layers:` applies to the whole project: an `environments:` override cannot set it.
- No asset can switch a rule off; rules change only here.
- An artifact asset obeys `reads` only, and must live in a layer (`gold.churn_model`, not
  `models.churn_model`) whose `write` is not empty.
- Checks under `checks/` are not reads: a gold check may compare with bronze.
- How to adopt the rules and fix what a deploy says: [Keep layers apart](../how-to/keep-layers-apart.md).

What a deploy says when the section is wrong (the line is the nearest key):

| Mistake | Message |
|---|---|
| `layers:` with no value, or `{}` | ``layers: is empty; declare bronze, silver and gold, each with reads, write and kinds, or remove `layers:` to deploy without layer rules. The medallion default: `layers: {bronze: {reads: [], write: [append, merge], kinds: none}, silver: {reads: [bronze, silver], write: [replace, append, merge, view], kinds: [staging]}, gold: {reads: [silver, gold], write: [replace, append, merge, history, view], kinds: [fact, dimension, wide, feature]}}` `` |
| `layers:` is not a mapping | ``layers: must map bronze, silver and gold to their rules, such as `bronze: {reads: [], write: [append, merge], kinds: none}` `` |
| A layer missing | ``layers: needs silver; once lakana.yaml has `layers:`, it declares bronze, silver and gold, each with reads, write and kinds. The medallion default for silver: `silver: {reads: [bronze, silver], write: [replace, append, merge, view], kinds: [staging]}` `` |
| A rule missing | ``layers.silver: needs `kinds:`; every layer declares reads, write and kinds. The medallion default: `kinds: [staging]` `` |
| A layer that is not a mapping | ``layers.silver: must be a mapping of reads, write and kinds, such as `{reads: [bronze, silver], write: [replace, append, merge, view], kinds: [staging]}` `` |
| A layer Lakana does not have | ``layers: `platinum` is not a layer; Lakana's layers are bronze, silver and gold, the top-level namespaces every table lives under. Remove it, or put its rules under one of those`` |
| A rule Lakana does not have | ``layers.silver: `reads_from` is not a rule; a layer declares reads, write and kinds`` |
| `reads` names no layer | ``layers.gold.reads: `raw` is not a layer; list bronze, silver or gold. Tables outside them are sources, which only bronze reads`` |
| A value listed twice | ``layers.gold.reads: lists `silver` twice`` |
| `write` names no write mode | ``layers.bronze.write: `incremental` is not a write mode a layer takes; list replace, append, merge, history or view`` |
| `kinds` names no kind | ``layers.gold.kinds: `star` is not a kind; list fact, dimension, wide, staging or feature, or write `none` `` |
| `kinds: any` | ``layers.gold.kinds: there is no `any`; list the kinds this layer's assets may declare, or write `none` if they declare none`` |
| `kinds: []` | ``layers.gold.kinds: an empty list would allow no asset; list the kinds this layer's assets may declare, or write `none` if they declare none`` |
| `kinds` neither `none` nor a list (`kinds: staging`) | ``layers.silver.kinds: must be `none` or a list of kinds, such as `[fact, dimension, wide]` `` |
| `reads` or `write` not a list | ``layers.gold.reads: must be a list, such as `[silver, gold]` `` |

## Jobs

A **job** is a name for a selection of assets, with an optional schedule, that can also start
after each deploy. It lives in `lakana.yaml`, so it is reviewed, versioned and rolled back with the
code, and a deploy swaps the jobs together with the assets.

A schedule starts the job at the times its `cron:` names, in its time zone. The scheduler checks
about once a second, so a run usually starts within a few seconds of the time; a busy scheduler or
a lock held by a deploy delays it to a later check. Four rules to know:

- **A scheduled run needs a run principal.** It runs as the service account bound to the
  deployment (`lakana deployment set-run-as`), never as a person. Without one nothing starts, the
  job shows the state `no run principal`, and the times that pass are not caught up: after you
  bind one, the next time fires, not the ones before it.
- **Only one run is active in a project.** A time that comes while another run is active waits
  and starts when that run ends. Only one start waits per job: later times merge into it.
- **A time is consumed even if its start fails.** When the bound principal is inactive or the
  job cannot start, the time does not come back; the audit event `JOB_START_DROPPED` says why, and
  `lakana job list` shows `run principal unusable` while the binding is bad. A pause that lands
  just after a time was taken does not stop that one run.
- **There is no catch-up.** After downtime (every worker stopped, for example) a job starts once,
  for the latest time it missed, and the run says how many earlier times it stands in for.

`lakana job list --env ENV` shows each job's state and next run; "Why is it waiting?" explains the
states. [Run a job on a schedule](../how-to/run-a-job-on-a-schedule.md) walks through it, and its section
[Cron and time zones](../how-to/run-a-job-on-a-schedule.md#cron-and-time-zones) has the rules for daylight
saving time and for the two day fields.

```yaml
jobs:
  daily_gold:
    select: ["gold.*"]           # shell globs over table names, as `lakana run --select`
    upstream: false              # as `lakana run --upstream`; default false
    downstream: false            # as `lakana run --downstream`; default false
    schedule:
      cron: "0 6 * * *"
      timezone: Europe/Berlin    # an IANA zone name; UTC when left out
    notify:
      webhook: team-alerts       # the name of a secret in the environment
      format: slack              # json (default), slack or teams
  hourly_silver:
    select: ["silver.*"]
    schedule: { cron: "15 * * * *" }
  by_hand:
    select: ["bronze.*"]         # no schedule: started by hand or through the API
  refresh:
    select: ["silver.*"]
    on_deploy: true              # also starts after each deploy; default false
environments:
  dev:
    jobs:
      daily_gold: { schedule: null, notify: null }   # no schedule and no notification in dev
  prod:
    jobs:
      refresh: { on_deploy: false }                  # not after a deploy in prod
```

- `jobs:` is optional. A job without `schedule:` has no timer.
- `select:` takes at least one pattern, with the meaning it has for `lakana run --select` (see
  [Selection patterns](../how-to/projects.md#selection-patterns)). A deploy refuses a pattern that matches no asset.
- `cron:` has exactly five fields: minute, hour, day of month, month and day of week. Each is `*`,
  a number, a range `a-b` or a comma list of these, with an optional step such as `*/15`. Months and
  weekdays may be three-letter names (`jan`, `mon-fri`). Weekdays count from 0 (Sunday) to 7, so 0
  and 7 are both Sunday and `fri-sun` is the same as `5-7`. The shorthands `@hourly`, `@daily`,
  `@weekly`, `@monthly` and `@yearly` are accepted. A sixth field for seconds is refused: a
  schedule fires at most once a minute. A deploy also refuses an expression that can never fire,
  such as `0 0 31 2 *` (there is no 31 February): change the day-of-month or the month field.
- Quote `cron:` in YAML. A value that contains `*` or starts with `@` is a YAML error unless it is
  in quotes: write `cron: "0 6 * * *"` and `cron: "@daily"`.
- `timezone:` is an IANA name such as `Europe/Berlin` or `America/New_York`. `UTC` is the default.
- `on_deploy:` is `true` or `false` (the default). With `true` the job starts after each deploy that
  makes another project version current in the environment (a new commit, or an earlier one
  deployed again over a newer one), as whoever deployed, who needs `RUN` there. A deploy of the
  commit already current, a dry run, a rollback and a failed deploy start nothing, and so does a
  deploy through a CI token whose trust rule does not opt in (`start_on_deploy_jobs`). [Start a job after each deploy](../how-to/run-a-job-on-a-schedule.md#start-a-job-after-each-deploy)
  has the rest.
- A job name follows the rules of a segment of an asset name: no dot, no slash, not empty.
  A new job name may not start or end with a space; a job that the environment's current deployed version
  already has under such a name keeps deploying until you rename it (after a rollback or a deploy
  that dropped it, the name counts as new) ([upgrade note](../explanation/upgrades.md#a-job-name-with-a-space-at-either-end-breaking)).
- An environment can change a job the file declares, with the same keys (`on_deploy` too); the rest
  of the job is kept, and `schedule: null` or `notify: null` removes its schedule or its
  notification there.
  It cannot add a job.

Every problem comes back with the file, the line, the cause and the next step, for example
``lakana.yaml:5: jobs.daily_gold.schedule.cron: a cron expression has 5 fields (minute hour
day-of-month month day-of-week), got 6. A cron here has no seconds field: a schedule fires at most
once a minute. Example: '0 6 * * *' is every day at 06:00``, or
``lakana.yaml:3: job 'daily_gold': select 'platin.*' matches no asset. Patterns are shell globs
over table names such as 'gold.*'; change `select:` or add the asset.`` The selections are checked
against the assets when you deploy the environment they belong to.

A project version that declares jobs has manifest version 5; one in which a job has `notify:` has
version 6, so that a worker of an earlier release refuses a project version whose notifications it
would never send.

### Notify a webhook

`notify:` names where a job reports a run that failed or recovered, that removed or retyped a
column, or a table it builds whose health signal fired ([the events](../how-to/get-told-when-a-job-fails.md#when-a-message-is-sent)).
It is optional; a job without it tells nobody.

- `webhook:` is the **name of a secret** of the environment, never the URL: the URL is a
  credential, so it stays out of the repository. A name has 1 to 255 characters and no space,
  control character or `:`.
- The secret is a JSON object with the URL under `url` and, to sign the `json` format, a
  `signing_key`. Create it in each environment that should notify (see
  [Manage secrets](../how-to/manage-secrets.md)):

<!-- source: docs/examples/get-told/run.sh#secret -->
```bash
printf '{"url": "https://hooks.example.com/services/T000/B000/XXXX"}' \
  | lakana secret create team-alerts --env dev --values-stdin
```

- `format:` is `json` (the default), `slack` or `teams`.
- `notify: null` under `environments:` turns the notification off in that environment; another
  `webhook:` or `format:` there changes only that key.
- A deploy refuses an unknown `format` and a `webhook` that is not a valid secret name, with the
  file, the line and the next step. It does **not** refuse a name with no secret: the deploy goes
  through and prints a warning that names the job, the secret, the environment and the command
  that creates it. A revoked secret gets its own warning: its name cannot be reused, so the warning
asks for a secret under another name in `notify.webhook`. A dry run words it as "would not notify".
  Only the name is looked up; the secret is not read.
- **Test it before a run fails.** `lakana job notify-test daily --env prod` sends a message with
  clearly fake run data to the job's webhook and waits up to 30 seconds. It prints `delivered`,
  or `failed:` with the reason (for example that the address is private, and how to allow it), or
  `still trying (attempt 2 of 5)` with the command that shows the result later. It needs the
  deploy right in the environment. A job without `notify:` in that environment is refused with
  the next step.
- `lakana runs show RUN --env prod` lists the notifications of a run with their state:
  `delivered`, `retrying (attempt 2 of 5)` or `failed: the server answered 404`. The guide
  [Get told when a job fails](../how-to/get-told-when-a-job-fails.md) shows the formats, the signature and
  every reason.

## The default of the checks

`checks.on_failure` sets what a check does when it fails, for every check of the project that
does not state `on_failure` in its own `/* lakana */` comment. It takes `block` or `warn`. The
order is the check's own value, then this one, then `block`. Use `warn` while you add checks to a
pipeline that already runs, so that a check you got wrong does not stop it, and `block` for an
environment that must not publish bad data; the example above warns everywhere except in `prod`.
A deploy and a dry run tell you when the default applies, with a line after the list of checks, for example
``2 checks take `on_failure: warn` from lakana.yaml.`` `keep` is refused as a
default (``checks.on_failure: must be block or warn (got 'keep'). `keep` leaves failing data
where readers find it, so it can only be set on a check: put `on_failure: keep` in that check's
/* lakana */ block.``): it leaves failing data where readers find it, so you choose it check by
check. [Check your data](../how-to/check-your-data.md#adding-checks-to-a-pipeline-that-already-runs) walks
through the order in which to turn checks on.

## Health

`health:` sets what each [table health signal](table-health.md#effects-warn-block-off) does for
every table the project builds: `warn` (the default), `block` or `off`. Write `off` alone to turn
every signal off, or a mapping:

```yaml
health:
  volume: block      # a write that suddenly adds or drops many rows is set back
  schema: warn
  freshness: off
```

An asset's own `health:` goes over it, signal by signal, and only an asset can name single columns.
`freshness` cannot `block`. A view and an artifact take no `health:`, also not from here. An
`environments:` override may set `health:` too, for example `off` in `dev`. A project that declares
`health:` deploys manifest version 14, which needs workers of this release or later.

## `secrets_scan`

What a deploy does with a project file line that looks like a credential, by gitleaks' rules and
Lakana's one addition for a password in a URL
([Keep credentials out of project files](../how-to/keep-credentials-out-of-project-files.md)):

| Key | Default | What it does |
|---|---|---|
| `on_match` | `warn` | `warn`: the deploy goes ahead and warns once per line, naming the file, the line and the rule. `block`: the deploy (and a dry run) is refused with the same lines. |
| `allow` | `[]` | Paths and patterns of paths, from the repository's root, of files whose matches are no credentials (never patterns of values, which could excuse any credential they match). `*` matches within one folder, `?` one character, `**` any depth; a path that ends with `/` names a folder and everything in it. At most 200 patterns of 500 characters each; no leading `/`, no `..` part, no backslash. |

`secrets_scan: block` and `secrets_scan: warn` are short for `on_match: block` and `on_match: warn`.
An `environments:` override merges key by key, so `secrets_scan: block` there keeps the top level's
`allow` list; `lakana init` writes `secrets_scan: block` for `prod`. A single line is excused by a
comment in the file's syntax that says `lakana: not-a-secret` (`-- lakana: not-a-secret` in SQL,
`# lakana: not-a-secret` in Python, YAML and TOML). An excused match, by a comment or by `allow`,
is recorded with the deploy (`credentials` of `lakana deploys show`) but neither warns, nor is
refused, nor is shown as `••••`.

## `models`

What the project trusts when it stores or loads a trained [model](models.md):

| Key | Default | What it does |
|---|---|---|
| `skops_trusted` | `[]` | Dotted Python type names, such as `analytics.transformers.Clip`, that skops may load beyond the types it knows. A model asset whose scikit-learn, statsforecast or sktime model holds a type outside skops's own, the [forecasting types Lakana trusts](models.md#storing-a-version) and this list fails at phase `validate`, naming the types; a scoring asset that loads such a model checks this project's own list, and fails at phase `inputs`. List a type only when you trust its code: loading the model runs it. A new name holds from the next deploy, which does not list it as a change. At most 200 names of 256 characters. |
| `load_pickle` | `[]` | Dotted names of models this project's scoring assets may load when a version is stored with `format="pickle"`, such as `gold.churn_model`. Without it such a version is refused before its file is fetched ([Loading a model](models.md#loading-a-model)). List a model only when you trust everyone who can deploy the asset that trains it. At most 200. |
| `pointers` | `{}` | Named versions of the models this project trains, per environment only: `gold.churn_model: {champion: 3, challenger: 5}`. The deploy checks each one and records every move ([Pointers](models.md#pointers)). A name is 1 to 32 lowercase letters, digits and underscores, starting with a letter, and not `current` or `latest`; at most 16 per model and 200 models. |
| `ab_tests` | `{}` | One A/B test per model this project trains, per environment only: `gold.churn_model: {name: retention_jan, split: {challenger: 10%}}`. `name` is 1 to 63 lowercase letters, digits and underscores, starting with a letter; `split` names one pointer and the share of entities it scores for, from `0.01%` to `50%` with up to two decimals. The deploy checks it and records every change ([A/B tests](models.md#ab-tests)). At most 200 models. |

A name that is not a dotted type name is refused at deploy:
``models.skops_trusted.0: lists a name that is not a dotted Python type name such as "mypackage.transformers.Clip"``.
An `environments:` override may set `models:` too; a list in it replaces the top level's. A
project whose `models:` is not empty, or that has a model asset or reads a model, deploys manifest version 17:
upgrade the server and every worker first.

Version numbers count per environment, so `pointers` is set only under an environment:

```yaml
environments:
  prod:
    models:
      pointers:
        gold.churn_model: {champion: 3, challenger: 5}
```

At the top level it is refused: ``models: `models.pointers` sets versions, and version numbers
belong to one environment; move it under `environments.<env>.models.pointers`.`` A name that does
not fit is refused with ``environments.prod.models.pointers.gold.churn_model.Champion: is not a
pointer name: use 1 to 32 lowercase letters, digits and underscores, starting with a letter, such
as `champion`; `current` and `latest` are not allowed``.

`ab_tests` is set only under an environment too, beside the pointers it splits between:

```yaml
environments:
  prod:
    models:
      pointers:
        gold.churn_model: {champion: 3, challenger: 5}
      ab_tests:
        gold.churn_model: {name: retention_jan, split: {challenger: 10%}}
```

At the top level it is refused: ``models: `models.ab_tests` starts an A/B test in one
environment, beside the pointers it splits between; move it under
`environments.<env>.models.ab_tests`.`` A share is a percentage, and a bare number is refused so
that `10` is read neither as 10 % nor as 0.1 %: ``environments.prod.models.ab_tests.gold.churn_model.split.challenger:
is not a share: write a percentage with up to two decimals, such as `10%` or `0.5%` ``. Above
half it is refused: ``… is above 50%; a challenger above 50% is a promotion: move the pointer
instead``. A test has one arm: ``… split: names 2 arms; an A/B test has one arm besides the
pointer that scoring assets act on, such as `{challenger: 10%}` ``.

## Retries and timeouts

Both `defaults:` in `lakana.yaml` (and its per-environment overrides) and an asset's front-matter
accept three run settings:

```yaml
retries: 2          # retries after a failed attempt (default 2)
retry_delay: 30s    # first retry delay, doubled per attempt ±20 %, at most 10 minutes (default 30s)
timeout: 15m        # wall-clock limit of one attempt (default: the operator maximum)
```

A duration is a whole number of seconds or `<n>h`, `<n>m`, `<n>s` parts in that order (`90s`,
`5m`, `1h30m`). They are resolved at deploy time and stored in the project version, so a scheduled run
needs no flags. The operator caps them: `LAKANA_RUN__MAX_RETRIES` (default 5) and
`LAKANA_QUERY_LIMITS__TIMEOUT_SECONDS`; a deploy that asks for more fails validation, naming the file.
Lowering a cap later applies to the next run. A task's query that passes its limit is stopped for
good: it gets `LAKANA_QUERY_LIMITS__KILL_GRACE_SECONDS` (10 s) to stop by itself.

Independent of the operator caps, `retries` is at most 10,000 and `retry_delay` and `timeout` are
at most one year (31,536,000 s); a larger value fails validation.

For example, with the `lakana.yaml` above an asset without run settings gets 2 retries, 30 s then
60 s apart (±20 %), and 10 minutes per attempt in `dev`; in `prod` 4 retries and 15 minutes
(the default operator maximum). An asset
that calls a flaky upstream can override just what it needs in its front-matter:

<!-- not tested: SQL is not parsed by the block checker; a test in `scripts/tests/test_docs_site.py` parses this header with the front-matter reader -->
```sql
/* lakana
retries: 5
retry_delay: 2m     # 2 m, 4 m, 8 m, then capped at 10 m
*/
SELECT * FROM bronze.partner_feed
```

`retries: 0` disables retries; a timeout, a lost worker and storage or network errors are
retried, validation errors and permission refusals never are.
