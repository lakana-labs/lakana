# Security

Referenced from `CLAUDE.md` when you are touching authorization, policy, secrets, or the
query path. The living, milestone-updated threat model — read it before implementing anything in this
area, not just this summary — is `docs/security/threat-model.md`. For where authorization and the
query path sit relative to `lakana-core`/`lakana-server`, see `docs/agent/architecture.md`.

## Rules of thumb (M3f)

- **Grants, row filters, and column masks bind to a table's or environment's id, never its
  name.** Never add a code path that matches one of these against a securable's *name* —
  a rename or a drop-and-recreate under the same name must not inherit access.
- **Never accept or honour a caller-supplied table location.** Lakana assigns every managed
  table's location itself (`ResolvedStorage.table_location`); `create_table` and
  `commit_table` refuse a caller-supplied `location`/`SetLocationUpdate` outright, and
  `write.data.path`/`write.object-storage.path`/`write.metadata.path` are refused as table
  properties for the same reason. Do not add a path that lets any of these through, even
  confined to the storage root.
- **A new managed table's location is claimed before its first file, and published behind a
  fence.** Any new path that writes a new managed location goes through
  `CatalogService._prepare_table` (which commits the `CLAIMED` record) and `_publish_table` (which
  runs `publish_location` in the transaction that inserts the row and rolls back when it moves
  nothing). Never write a file under a location without a record, never insert an `ICEBERG` row
  without the fence, and never delete table files outside `lakana_core.catalog.location_sweep` or
  `_release_location` (`lakana_core.catalog.orphaned_locations` deletes only through the sweep's
  purge). See "Table locations" below.
- **An `EXTERNAL` table claims an exclusive `raw/<dir>` directory**
  (`lakana_core.catalog.external_location`), not an arbitrary glob. Any new code that lists
  or resolves an external table's files must go through `parse_external_location`/
  `check_claim_free`, never `fnmatch` against a raw pattern directly.
- **A task token may only ever perform the actions in `TASK_TOKEN_ACTIONS`**
  (`lakana_core.grants.authorization`). If you add a new `Action`, decide explicitly whether
  a task token should ever be allowed to invoke it — the default for anything not added to
  that set is refusal, and that default is deliberate.
- **A CI token may only ever `DEPLOY` on its own environment** (`GrantAuthorization._ci_scope_refusal`),
  and each `DEPLOY` check decides what that allows (`lakana_core.ci_oidc.scope`). A new `DEPLOY`
  check must decide it too, and go into `test_ci_token_enforcement.py`'s `_DEPLOY_CHECKS`; see "CI
  OIDC exchange and CI tokens (#15)".
- **Environment creation and storage changes are instance-scoped, not environment-scoped.**
  `create_environment` and `update_environment_storage` authorize
  `Action.MANAGE_ENVIRONMENT` at instance scope; do not change either to authorize against
  the target environment's own name, which would let a grant for a not-yet-existing name
  create or re-root it.
- **A write that removes or takes a name a deployed project owns asks `defining_file` in core;
  never add such a check in a route only.** The Iceberg REST catalog, the CLI and the SDK reach
  the same core methods, so a check in core covers them all ("Catalog management (M7 part 3b)").
- **Every identity or policy mutation records an audit event, in the same transaction as
  the change.** Adding a new mutation to `GrantService`, `SecretService`,
  `CatalogService`, `PatService`, `TaskTokenService`, `GroupService`,
  `PrincipalService`, or `CiTrustRuleService` without an accompanying `AuditService.record` call
  is a gap, not a style choice — see "Audit log" below for the event types and detail shapes already in
  use.
- **A route that shows a deployed file takes an object reference, never a path, commit or version,
  and shows content only to a reader of the environment and of every table the file uses, with no
  policy applying to them.** Every such route asks one function,
  `lakana_core.projects.definition.passes_content_gate`, per file (the project-versions route asks
  `ContentGate`, the same function batched for a request: #589), and records each file it shows
  as `SOURCE_VIEWED` (fail-closed): "Defined in" and the project-versions route (#560), whose
  version id selects a stored manifest, never a file on disk. A view's stored SQL is such a text
  too: `CatalogService.describe_table` shows it only through the same gate (#587).

## Syntax errors name only the reader's own SQL

`lakana_core.sql_syntax.describe_syntax_error` quotes up to 40 characters where the parser
stopped, so it is only for SQL the reader wrote (the worker parses it first, in `check_blacklist`).
Anything parsed from **stored or generated** text must never reach a reader through it. The
parse sites under `packages/*/src` are:

- reader's own query (`check_blacklist`, `extract_table_refs`, `extract_lineage` in
  `pipeline._statement_of`): the syntax message, with line and column, to the reader;
- a check's stored SQL in a query of its rows (`pipeline._statement_of`, #588):
  `CHECK_ROWS_SQL_REFUSED`, none of its text, for a refusal and a syntax error alike (also one the
  rewrite raises later);
- a stored view's SQL in `query_rewrite._expand_into`: `View 'gold.v' could not be read. Ask its
  owner to recreate it.` — the view the reader named, none of its text, since the reader may
  lack READ on what it references; the two re-parses of the expanded statement
  (`pipeline._resolve_and_rewrite`) say the same when the statement contains a view;
- a stored view's SQL in the view diagnosis (`check_blacklist` in `pipeline._diagnose_views`,
  so that no view's text reaches DuckDB unchecked, also when the guard has become stricter since
  the view was created): `VIEW_REFUSED_BY_GUARD`, which names the view and asks its owner to
  recreate it, none of its text, for a refusal and a syntax error alike;
- stored row filters and column masks (`PolicyResolver`, `_substitute_context_functions`): a
  `ValidationError` that names no text; on the ordinary read path it is inside the opaque
  resolution wrapper, so the reader sees `Resolving the tables this query reads failed
  (ValidationError).` and nothing more;
- generated reader statements (`rewrite_query`, which hold the policies): "A stored row filter or
  column mask on a table this query reads could not be read. Ask an administrator to correct or
  remove it." — only after the reader's tables were authorized, and it names no table;
- deploy-time parsing (`projects/parse.py`, `deploys.py`) and write-time policy validation
  (`policy/expressions.py`): text the deployer or administrator wrote themselves.

A `RecursionError` from the parser is the query's nesting depth: cause `invalid_query`, "nested too
deeply", permanent for a SQL task. `SqlTooComplexError` (see "The work of one parse is bounded")
is a `RecursionError` and is handled the same, with a message of its own (`nesting_reason`). Every string from sqlglot is cut to 2,000 characters before it
is processed and the module uses no regular expression, because a running pattern is not
interrupted by the query timeout; the message is at most 300 printable characters.

## Policy expressions are type-checked when they are created

A row filter or column mask runs on every stored value, so one that needs an implicit conversion
fails every query it covers, on the first value that cannot be converted (GHSA-32q2-rpmr-586j).
`lakana_core.policy.expression_types.check_expression_types` refuses that at creation, in the same
place that checks the columns exist (`_check_columns_exist` in `row_filters.py`,
`_check_column_exists` in `column_masks.py`), against the schema whose id the policy records, so the
types checked and the `schema_id` stored are one read. The same `TableDescription` also gives the
`field_ids` the policy stores (`policy.field_binding.bind_policy`, through
`policy.columns.binding_for`), so schema id, types and binding are one read. Rules: a comparison is
accepted only when DuckDB's implicit cast cannot fail. Both sides are of one kind (text; date/timestamp; otherwise
the same type; a `timestamptz` only with a `timestamptz` column or a `TIMESTAMPTZ` literal with
its offset from UTC, because the read does not pin the time zone). For numbers, a literal must be exactly representable in the column's type (integer
range, `decimal(p,s)` places and digits with no exponent, finite and in range for floats), and two
columns must be integers, `float`/`double`, or decimals of the same precision and scale. A
comparison with `NULL` is refused. `AND`/`OR`/`NOT` and a filter as a whole need booleans; a minus
sign goes only before a number literal; `substr` takes whole-number literals in the 32-bit range;
`||`/`md5` need text. A mask must keep its column's type: `query_rewrite._masked_projection` wraps
it in `TRY_CAST(<mask> AS <type>)` when the mask row has `type_checked` (set on every mask created
since migration 0036; false for older ones, which a read leaves as written). The target is a
structured `sqlglot` `DataType` from `lakana_core.policy.cast_types`: for an Iceberg table from
the column's `pyiceberg` type, for a raw-zone table from the stored Arrow type name through a
closed list of the exact names pyarrow prints (decimals from two integers). It is never parsed
from a type string, because a raw-zone struct's field name is free text. A column of any other
type (struct, list, map, nanosecond timestamp, unknown) has no cast, and creation allows only
`NULL` or the column itself as its mask. Creation accepts only values that cast cannot fail on. The check and the cast apply to Iceberg and Parquet tables only (`policy.columns.type_checks_apply`, from `TableDescription.file_format`): a CSV or JSON table has no stored schema, DuckDB infers its own types at read time, so its filters are checked against the subset only and its masks are stored with `type_checked` false. A type the table does not declare in a form the check knows is refused (fail
closed, never guessed). The only conversion a policy may contain is a typed `DATE '...'`,
`TIMESTAMP '...'` or `TIMESTAMPTZ '...'` literal, which `validate_restricted_expression` accepts
only for a string literal that is a real date or moment in the exact `YYYY-MM-DD[ HH:MM:SS[.ffffff]]`
form, and for `TIMESTAMPTZ` only as `YYYY-MM-DD HH:MM:SS[.ffffff]+HH:MM` with an offset from -12:00
to +14:00 written right after the seconds; it is a constant, so it cannot fail on a stored value.
The offset is what keeps a filter on a `timestamptz` column host-independent (#175): the read
leaves the session's `TimeZone` at the host's (only the other modes pin UTC), and DuckDB reads a
`TIMESTAMPTZ` text without an offset in that zone, and the text after a space (`... +00:00`,
`... UTC`) as a zone name, which fails every read. So no form but the exact offset is accepted,
and on a type-checked table no `DATE` or `TIMESTAMP` value is compared with a `timestamptz` (that
conversion is in the host's zone too). A CSV or JSON table has no type check
(`type_checks_apply`), and DuckDB reads its timestamps and dates without a zone, so a `TIMESTAMPTZ`
literal there would be compared after a conversion in the host's zone: a filter or mask on such a
table that holds one is refused (`refuse_zoned_literal_without_types`). A Parquet
`timestamp[ns, tz=…]` column is read as TIMESTAMPTZ_NS and the literal is cast up to it, which
fails outside the nanosecond range, so such a column gets the `ns` kind
(`cast_types.is_zoned_nanoseconds`) and the literal's UTC moment is checked against that range.
`test_a_filter_on_a_timestamptz_column_selects_the_same_rows_in_every_time_zone`,
`test_a_mask_written_as_a_moment_reads_the_same_instant_in_every_time_zone` and
`test_a_moment_is_refused_on_a_csv_table_whose_reads_move_with_the_time_zone` (`lakana-worker`)
read with `TZ` set to Tokyo and to Los Angeles. Any other `CAST`, `TRY_CAST` or `::` stays outside the subset.
A comparison of a date with a timestamp is accepted, and the read compiles its date side to
`TRY_CAST(<date> AS <timestamp type>)` (`query_rewrite._compiled_row_filter`, from the column
types in `TableSource.mask_types`): a date outside the timestamp range becomes `NULL`, the
comparison is unknown and the row hidden, never an error (#178). This is fail-closed only because
the filter subset has no `IS NULL`, `IS DISTINCT FROM` or `COALESCE`: adding one of those to the
subset must revisit it. A new
node type added to the subset needs a rule in `_Checker.type_of`; one without a rule is refused
(`its type could not be determined`). Existing policies are not re-checked; the read path is
unchanged and still replaces the engine's text with a fixed message.

## Names in log lines and in CLI output

A table, namespace, artifact, environment, asset or file name can hold a line break or an escape
sequence, so it can forge a log record or recolour a terminal.

- **Log calls** (`lakana-core`, `lakana-server`, `lakana-worker`): pass such a value through
  `lakana_core.identifiers.shown` (ASCII-escaped, 200 characters). That includes a path or an
  object key built from a name (a code tarball's path holds the repository's name). Ids, counts,
  enum values and `type(exc).__name__` need nothing.
  `packages/lakana-core/tests/test_log_untrusted_names.py` walks the syntax trees of
  `packages/*/src` and fails on a call of `logger`, `log` (and the `_`-prefixed and upper-case
  spellings) at any level whose message or any other argument or keyword value (an f-string, `%`
  formatting, `.format(...)`, `+`, `extra=`) contains `.dotted()`, an attribute `.name` or a
  variable `asset` outside a call to `shown`. It does **not** catch a name assigned to a variable
  on an earlier line (`name = row.name` then `logger.warning("%s", name)`), a logger with another
  name (`self.logger`, `logging.warning`), `logger.log(level, ...)`, and it cannot see inside an
  exception: `logger.exception` prints the traceback with the exception's text (the formatter below
  escapes control characters there, on output), and core still
  raises some exceptions with a raw `ref.dotted()` in their message. Read each new log call; extend
  the guard's lists when a new kind of name appears.
- **Every record, in one place.** `lakana_core.log_setup.SafeFormatter` (installed by
  `configure_logging`) and `lakana_server.log_config.uvicorn_log_config()` (uvicorn's loggers do
  not reach the root handler) escape control characters in the **final** text of a record:
  message, exception text, traceback, stack. Same notion and form as the CLI's `safe_text`
  (C0 except the line feed, DEL, C1, the bidirectional controls, the Unicode separators; `\x1b`,
  `\u202e`; a tab is four spaces, a lone surrogate `\ud800`; the set is `log_setup.UNSAFE`); a backslash is **not** doubled, so `shown()` and `%a` output stays as it is. The
  line feed is kept for tracebacks, but every line after the first starts with
  `    | ` (`CONTINUATION_PREFIX`), so no text can start a line that looks like a record (a time,
  a level, a logger name). The formatter never raises (a bad `args`, a failing `str()` or `repr()`
  give a line with the formatter's own header, the call site and the traceback, ending in a constant
  string at worst). A record is cut at 1 MiB of text (`MAX_RECORD_CHARS`) with a count. It exists only where Lakana installed it: an embedding process with its own
  root handler keeps its own formatting, and **`shown()` at the call sites stays necessary**.
  Query child processes (`lakana_worker.query_child`) configure no logging; the worker logs the
  end of their stderr with `%a`. Uvicorn's colour is off (an escape sequence).
  **What it promises:** line integrity and no raw control characters. **What it does not:** field
  integrity inside a line; uvicorn passes a request's query string raw into its quoted request
  line, so a client can still write text that looks like a field there. With
  `LAKANA_DATABASE__ECHO=true` SQLAlchemy adds a handler of its own; `lakana_core.db.create_engine`
  gives it the same formatter. The engine has `hide_parameters=True`, so neither the echo nor
  the text of a `StatementError` (an `IntegrityError`, an `OperationalError`) ever carries bound
  values such as a secret's ciphertext, nonce or wrapped key; a debugging session sees the
  statement without its parameters (pin: `test_the_echo_and_statement_errors_never_show_parameters`).
- **CLI** (`lakana.cli._output`): `inline` makes one name safe for a line; `done` and `emit` of a
  plain string pass the whole text through `safe_text`, which escapes every control character and
  keeps the lines. Escaping is idempotent, so `done(state, f"Deleted {inline(name)}")` is escaped
  once. The data fields of JSON output are never escaped by us (JSON encodes them itself); the
  human-readable `message` of `done` without a result object is the same sentence as in table mode,
  so its names are escaped.

## New names that could look like another (#593, #609)

A new namespace, table, view or column name is shown in every list, breadcrumb, grant and query,
so two that look alike but differ let one person's table pass for another's. The decision (#609,
option A, refined on #789 and its security review): every new name gets the look-alike
protection, and namespace, table and view names also an allowlist; a column name keeps its
visible symbols. In order:

| Check | `check_new_name` (namespaces, tables, views, rename and undrop targets) | `check_new_column_name` (columns of `catalog.metadata`, `create_or_replace_view`, `create_external_table`) |
|---|---|---|
| `refuse_percent_in_new_name`: no `%` | yes | no |
| `refuse_hidden_characters` (#593): no `Cc`, `Cf`, `Cs`, `Zl`, `Zp` | yes | yes |
| `refuse_outer_whitespace` (#652): no space at either end | yes | yes |
| `refuse_characters_outside_name_allowlist` (#609): only letters (`L*`), combining marks (`M*`), decimal digits (`Nd`) and `NAME_SYMBOLS` (`_`, `-` U+002D, the plain space U+0020), but none of `SEPARATOR_LIKE_CHARACTERS` | yes | no |
| `refuse_look_alike_characters` (#609): see below; then NFC | yes | yes |

`look_alike_character` refuses, each with its own sentence (`LookAlike`):

- **Drawn as nothing** (`_DRAWN_AS_NOTHING`): Unicode's default-ignorable code points, whatever
  their category (U+034F COMBINING GRAPHEME JOINER, the variation selectors U+FE00–U+FE0F and
  U+E0100–U+E01EF, the Mongolian ones, U+17B4/U+17B5, the Hangul fillers U+115F, U+1160,
  U+3164, U+FFA0, which are `Lo`), and the blank glyphs that are not default-ignorable: U+2800
  BRAILLE PATTERN BLANK and U+1D159 MUSICAL SYMBOL NULL NOTEHEAD (`So`), U+16FE4 KHITAN SMALL
  SCRIPT FILLER (`Mn`). NFC keeps all of them. The list was checked against
  `Default_Ignorable_Code_Point` (Unicode 17); the blank glyphs come from the known lists of
  invisible characters.
- **Another space**: every `Zs` but U+0020.
- **Unassigned and private use**: `Cn` (unassigned code points and the 66 noncharacters, such as
  U+FDD0 and U+FFFF) and `Co`. A browser draws them as nothing or as a box, and a later Unicode
  version may assign a `Cn` anything. `Cn` is the running Python's: a character newer than its
  Unicode version (3.11 has 14.0) is refused as unassigned. On a newer Python it is judged by
  its category; a newer letter that looks like a separator is still refused, because
  `SEPARATOR_LIKE_CHARACTERS` is generated with unknown characters as candidates (see below),
  and a Python whose Unicode is newer than the table's fails a test until the table is
  regenerated.
- **A loose mark**: a combining mark (`M*`) with no letter (or mark of a letter) before it, at
  the start, on a digit (keycap U+20E3) or on a symbol.
- **A repeated mark**: the same nonspacing mark twice in a row, counting the marks NFC composed
  into the letter (`é` + U+0301 is refused like `e` + U+0301 + U+0301), as UTS #39 (5.4) suggests.
- **Too many marks**: more than `MAX_COMBINING_MARKS` (4) marks on one letter, counted the same
  way.

The allowlist leaves to `look_alike_character` what it judges whatever comes around it (drawn as
nothing, spaces, `Cn`, `Co`), which names it more exactly.

**NFC** (`unicodedata.is_normalized`) is checked last, after every character check, and the NFC
form is run through every rule of the caller (`composed_check`: `check_new_name` or
`check_new_column_name`) before it is suggested. When it would be refused, that refusal is given
instead, so a suggestion is always a name that would be accepted (`a` + U+0301 + U+0323 + U+0301
composes to `ạ` with the acute twice and is refused as a repeated mark).

**Separator-like characters** (`SEPARATOR_LIKE_CHARACTERS`, `lakana_core/separator_like.py`):
every letter, mark or digit the allowlist would accept whose skeleton in Unicode's
`confusables.txt` holds `.`, `/`, `\` or `:` (#789, option A). U+A4F8 LISU LETTER TONE MYA TI
(`Lm`), U+1D16D MUSICAL SYMBOL COMBINING AUGMENTATION DOT (`Mc`) and the Arabic-Indic zeros
U+0660 and U+06F0 look like `.`, so `sales` + U+A4F8 + `daily` would read as the dotted path
`sales.daily`; U+30CE KATAKANA LETTER NO and its halfwidth form look like `/`, U+4E36 like `\`,
the visarga of Devanagari and seven other scripts and U+11DD9 TOLONG SIKI SIGN SELA like `:`.
The table is generated, never edited: `scripts/separator_like_characters.py CONFUSABLES_TXT`
writes it from a local copy of the file (version 18.0.0 of 2026-08-06, 25 characters). The
script takes categories from the running Python but counts a source character that Python does
not know (`Cn`) as a candidate, so the table is the same on every supported Python: U+11DD9, a
letter of Unicode 17, is in it although Python 3.14 runs Unicode 16 (an older Python refuses it
as `Cn` anyway). `--check` compares the entries and the date, not the text, and passes on 3.11
to 3.14. The module records the Unicode version it was written under (`UNICODE_VERSION`,
16.0.0); `test_this_pythons_unicode_is_not_newer_than_the_table` fails on a Python whose Unicode
is newer (3.15 and later), asking for a regeneration from a `confusables.txt` at least as new
and a review of the new entries.
`scripts/tests/test_separator_like_characters.py` regenerates it from the checked-in excerpt
`scripts/tests/confusables-excerpt.txt` (every line behind an entry, and lines that must make
none) and compares, without the network. The file has no line whose source is a sequence; a
test of its own pins that such a line is skipped. Refused in namespace, table and view names with their
own sentence (`… which looks like '.', a separator, so the name could read as a path of two
names`); allowed in a column name, since they are visible and a column is shown only inside its
table. A letter whose skeleton holds other punctuation is allowed: `ð`, `ŀ`, `ʔ`, `ʼ`, `ʻ`, `正`,
the Lisu comma tone letter U+A4F9 and the Canadian syllabics with a middle dot.

**Accepted casualties of the separator rule:** real letters that still look like a separator are
refused in table names: Japanese `ノ` (U+30CE) and `ﾉ` (U+FF89), the CJK ideographs `丶` and `丿`,
Coptic old esh, the vertical kana repeat mark, the IPA length mark `ː` (U+02D0), the visarga in Devanagari, Gujarati, Brahmi,
Kaithi, Sharada, Siddham, Takri and Dogra, the Tolong Siki sign sela, the Meetei Mayek lum iyek and the Lisu tone letters
that look like `.`, `..`, `.,` or `:`. None of the Canadian syllabics maps to a separator. Such a
word needs another spelling in a table name; a column name keeps it.

**Why marks are allowed:** NFC composes what it can (`e` + U+0301 is `é`), but Devanagari, Arabic,
Thai and others write vowels and viramas as marks that have no precomposed form, so refusing
`M*` would refuse those scripts.

**Why U+0020 stays:** #652 decided that a space inside a name stays allowed, and CSV headers such
as `Order ID` are common column names; once every other space is refused, a plain space cannot
pass for another character. `-` is kept for names such as `daily-orders`; in a table name
U+2010 HYPHEN and U+2212 MINUS SIGN, which look like it, are refused (`Pd`, `Sm`), as are `$`,
`#`, `(`, `²`, `Ⅻ` and every other symbol or punctuation mark.

**Why columns keep their symbols:** a column name comes from a query's unaliased expression
(`count(*)`) or a file's header (`price ($)`) as often as from a person, it is shown only inside
its table, and visible symbols do not hide or impersonate anything. So a column may hold `(`,
`*`, `$`, `#`, `\`, `%`, U+2212 and the like; only the look-alike check applies.

**Stored names.** Lookups, listings, renames away and drops do not judge a name, and none needs to:
the upgrade to 0.26 stops while a namespace, table, view or artifact has a name today's rules refuse
(`lakana_core.upgrade_check`). Only a dropped table's record can still hold one, so `undrop_table`
judges the old name and takes a new one with `--as`, a create judges it like any new name
(`CatalogService._stored_dropped_names` lets only a reserved suffix and the dropped table's own
top-level columns, `dropped_columns`, pass), a deploy refuses an asset of that name, and a rebuild
judges the name before anything is dropped.

**The same existence leak on create.** A person with `CREATE_TABLE` in a namespace who creates a
table with a column name today's rules refuse learns whether a dropped table of that name with that
column has a tombstone there: the create succeeds instead of answering 422. Accepted, like the
deploy's: it tells only that such a table existed at that path within the undo period, and the name
is in the request, so nothing about other tables is learnt (pin:
`test_a_dropped_tables_columns_may_be_created_again_but_not_a_refused_name`).

**Deploy** (`DeployService._new_name_issues`, in `validate_against_environment`): an asset whose
table does not exist has its table name and each namespace component that does not exist checked
with `check_new_name`, and a reserved suffix refused unless a tombstone holds the name, so `price$.sql` fails the deploy
with the run's sentence and an NFD file name is told its NFC form; artifact assets are left out.
Existence is read from the rows, whoever may read them, so a deployer learns that a table with a
reserved suffix exists (or was dropped within the undo period); accepted, since only such names
give a different answer.

**The web interface** marks the wider set (`NAME_INVISIBLE` in `ui/src/shell/VisibleText.tsx`:
default-ignorable, U+2800, U+16FE4, U+1D159, every space but U+0020, `Cn`, `Co`, besides
`INVISIBLE`) only where a namespace, table, view or column name is shown (the `name` mode of
`VisibleText` and `VisibleTspan`, `markedName`): the Catalog's tree, list places, dropped and
expiring views, breadcrumbs, page titles, the table header and page, columns, references,
lineage, the orphans and table lists, the namespace dialogs, notes and actions, the access and
health tabs' column names, row-filter and mask columns, the task rows' assets, the dialogs that
name a table, the preview, the result grid's column names and the editor's completion and
hover. Free text (descriptions, labels, snippets, reasons, display names,
expressions, messages) and file names keep `INVISIBLE`, so French spacing, a pasted no-break
space and emoji with U+FE0F show as they are, and `Monthly revenue` with a no-break space still
saves as `Monthly-revenue-….csv`.

**Not covered, accepted:**

- Letters of different scripts that look alike (Latin `o` and Cyrillic `о`) and compatibility
  forms (fullwidth `ｏ`): both are letters in NFC. Names are compared exactly, so such twins are
  two names; the web interface does not mark them.
- Non-Latin decimal digits (Devanagari `१`, Arabic-Indic `١`, which looks like `1` or `l`) and
  every letter whose skeleton holds no separator: `SEPARATOR_LIKE_CHARACTERS` covers only
  skeletons with `.`, `/`, `\` or `:`, so `ð`, `ʔ` (`?`), `ʼ` (`'`) and U+A4F9 (`,`) pass.
- A single mark on a letter that reads as another letter: `pri̇ce` (`i` + U+0307 COMBINING DOT
  ABOVE) reads as `price` in most fonts.
- The CLI escapes only the #593 set, so it shows a stored name holding U+3164 or U+2800 as blank,
  and a no-break space as a space.
- A stored name inside a nested column of a re-created table is still judged as new.
- Other names (repositories, groups, tokens, secrets, package indexes, artifacts) keep the #593
  and #652 checks only.

## Request bodies: a JSON limit, authentication first, a limit per streamed route

Every body is one of two kinds.

| Route class | Routes | Limit |
|---|---|---|
| JSON body (a pydantic model, or an Iceberg REST request) | every route with a body model | `Settings.request_body.max_bytes` (`LAKANA_REQUEST_BODY__MAX_BYTES`, 1 MiB), `BodyLimitMiddleware`: 413 before FastAPI reads a byte, before authentication; one rule: a numeric `Content-Length` over the limit is refused at once; otherwise the bytes are counted as they arrive and reading stops at the limit, whatever the headers say (`Content-Length` beside `Transfer-Encoding: chunked`, a non-numeric length, no header), so at most the limit is held; a client that disconnects part-way is passed on, not waited for |
| Streamed, read by the route itself | table append and replace (`POST`/`PUT .../tables/{name}/data`), a part of a table upload (`PUT .../tables/{name}/uploads/{id}/parts/{n}`, the append's own limits), artifact manifest (`POST .../artifacts/{name}/uploads`), artifact blob (`PUT .../uploads/{id}/blobs/{sha256}`) | each its own: `Settings.append.max_bytes`, `MAX_MANIFEST_REQUEST_BYTES` (16 MiB), the manifest's file sizes. Marked with `@streams_its_own_body`; `tests/test_body_limit.py` lists them, so a new streamed route fails that test until it is listed |
| No body | everything else | none needed |

**Places.** Before a route runs, `AdmissionMiddleware` (`lakana_server/admission.py`) gives the request one of
`LAKANA_REQUESTS__MAX_CONCURRENT` places, or answers 503 `server_busy`. One account holds at most half, counted by the principal
its credential was verified as. A request counts for the client's address until that check, and such requests hold at most half
together; people and they share three quarters, tasks have three quarters of their own. The credential is the value that `get_principal` verifies
(`credentials.presented_credential`), so nothing else in a request changes whose it is. When the check refuses the
credential itself (unknown, revoked, expired, ended, account not active), it is forgotten and all requests with it count for their own address again
(`Admission.refused`). A missing CSRF token or a route for tokens only is refused before the session is judged, so `get_principal` then asks
`SessionService.works`, which neither extends nor ends it: a working session keeps its share, an ended one does not. A new refusal before the check must do the same.
A request for a route without `get_principal`, or for no route, counts for the address from the start: `api.routing.credential_check` reads that
from the routes, so a new open route needs no entry. An answer without a check never changes how other requests count.
That memory (a SHA-256 digest of the credential to an account's id) orders requests and is never read by an access decision: every request is authenticated as before.

A new route whose body is JSON gets the limit and the next rule with no work. A route that streams its
own body must carry `@streams_its_own_body` and its own bound.

**Authenticate before the body is decoded.** FastAPI reads and decodes a JSON body before any dependency
runs. `AuthenticateFirstRoute` (`lakana_server/api/routing.py`, the `route_class` of every router,
including `IcebergRoute`) runs `get_principal` first for a route that has a body model and depends on it,
and stores the principal on `request.state` under the private name `PRINCIPAL_STATE_KEY`;
`get_principal` returns it, if it is a `PrincipalRef`, instead of verifying and auditing the
credential a second time. `test_body_limit.py` reads the running app (`create_app`), not the `ROUTERS`
tuple: every route with a body is an `AuthenticateFirstRoute`, and every route but `/healthz`, `/readyz`,
`/metrics` (there only while its token is set, and behind that token),
`/v1/config` and the open routes of `_OPEN_ROUTES` (the CI token exchange, and
`POST /api/v1/sign-in/links/describe` and `/links/redeem`, whose link is the proof) depends on
`get_principal`, however it got into the app. A request with no credential, or a wrong one, is 401 and is
audited and rate-limited as before. The limit above bounds what a caller *with* a credential can make
the server decode.

**A rejected secret body echoes nothing the caller sent.** The validation handler
(`errors.py`) drops each problem's `input`. A mapping key still reaches the error's `loc`, so the
secrets bodies validate `values` with `SecretValues` (`api/platform/schemas.py`), whose single message names
no key and no value. The storage `options` of an environment (`StorageConfigIn.options` on create,
`EnvironmentStorageUpdate.options` on `PATCH .../storage`) can carry inline S3 credentials too, so
both use `StorageOptions` / `OptionalStorageOptions`, which refuse a bad shape with one message that
names no key and no value. One other request body carries a credential: a sign-in link's secret
(`POST /api/v1/sign-in/links/redeem`, a plain string field, so a validation error names the field
and never the value). Tokens and secrets are otherwise in headers or are only ever returned. The
application logs no request body (`test_the_secret_appears_in_no_log_record`).

## The web interface's files (M7)

`lakana_server.ui` serves the built interface at `/`, unless `LAKANA_UI__ENABLED=false`.
On by default and never configured, it answers browsers at `http://localhost:<LAKANA_PORT>` only
(any other `Host` gets 421) and warns at start when the server listens beyond this machine; the REST
API, `/healthz` and bearer clients answer at every address as before
(`test_an_instance_that_never_configured_the_interface_serves_it_on_localhost_only`). It is the same origin as the API, so the interface needs no CORS and no
cookie set for another host.

- **No privileged way in (rule 2).** The interface calls only the public REST API, with the
  user's own credential. The server gives it no endpoint of its own and no route besides its
  static files; it has nothing an API client lacks. Its credential is a browser session, a
  credential of `get_principal` like a token: "Sign-in: links, sessions, passkeys (M7 1b)".
- **No joined request path.** Hashed files under `/assets/` go through Starlette's
  `StaticFiles`, which normalises the path and refuses an absolute one, a NUL byte and any path
  whose real path (symlinks resolved) leaves `assets/`. Every other file (`theme-boot.js`, the
  favicon, `licenses/...`) is looked up by name in a dictionary built when the app starts from
  the files whose real path is inside the build; the request's path is only ever a key. A
  symlink out of the build is never listed. `test_ui_serving.py` tries encoded `..`
  (`%2e%2e`, `..%2f`), backslashes, absolute and doubled slashes, NUL and symlinked files and
  directories.
- **The API keeps its answers.** Every other GET or HEAD answers `index.html`, so a deep link
  (`/catalog/sales.orders`: table names have dots, so there is no "has a dot, so it is a file"
  rule) loads the app. That fallback route never matches a path whose first segment belongs to
  the API (`reserved_segments`: the first segment of every route registered before it, plus
  `api`, compared in any letter case), so an unknown `/api/v1/...` or `/v1/...` path stays the
  API's JSON 404 and a wrong method its 405, never a page a client would parse as success. Nor
  does it match a path with a `.` or `..` segment, an empty segment before the end (a doubled
  slash: `//api/...`) or a backslash (`/./api/...`), which no browser sends. It is not in the OpenAPI document.
  `test_turning_the_interface_on_changes_no_api_answer` compares status, type and body with the
  interface on and off, and `test_an_unnormalised_api_path_answers_as_without_the_interface`
  does so with raw ASGI paths a client would have normalised.
- **Registered last.** `mount_ui` runs after every router, and the pages are the last route: a
  route added later would be shadowed by them when the interface is on, and a route whose first
  segment is a path parameter (`/{tenant}/...`) makes `reserved_segments` refuse to start. Both
  are pinned by tests. FastAPI 0.141's `app.frontend()` (low-priority routes tried after all
  others) would lift the ordering rule, but it is no drop-in: its fallback keys on
  `Accept: text/html` and has no reserved segments, so a browser opening `/api/v1/nope` would get
  the page. Revisit it at the next FastAPI-related change.
- **Strict headers.** Every response of the interface (page, files, its 404s) carries
  `Content-Security-Policy`, with one source: `ui/csp.ts`. The build writes it to `csp.txt`
  (`ui/build/csp-file.ts`), the server reads that file at start-up (`ui.read_policy`) and sends
  it, and `vite preview`, so every Playwright run, sends the same constant. The header therefore
  always matches the build actually served. A missing policy file, a `csp.txt` that is a link (it could point outside the build), or one
  the server could not
  send as one header (empty, a line break or other control character, not ASCII, no
  `default-src`), refuses the start. The other headers are
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer` and `X-Frame-Options: DENY`.
  The policy allows only the own origin, no inline script, inline style only for the two
  hashed library texts, no `data:` URL, no frames; images also from `blob:` (`img-src 'self'
  blob:`, M7 part 2), for profile pictures: a picture read needs the CSRF header like every
  cookie request, which an `<img src>` cannot send, so the interface reads it with `fetch` and
  shows an object URL. Only this origin's script can make one, from bytes it read from its own
  API, and an image executes nothing; `ui/build/csp.test.ts` pins every directive, and the
  smoke and server Playwright tests load a picture under the policy with no console error.
  Content types come from a fixed table, not
  the machine's MIME database; an unknown suffix is `application/octet-stream`. API responses
  get none of these headers. An addition to the policy or a relaxed header needs its reason in
  the pull request that makes it.
- **Caching.** Only `/assets/` (names carry a content hash) is `immutable` for a year; the page,
  the root files and the licences are `no-cache`, and a 404 is never cached for good.
- **Fail at start.** Turned on without a built interface (no `index.html`, no `assets/`, or a
  missing or malformed `csp.txt`), the server refuses to start (`UiNotBuiltError`) instead of
  serving errors.
- **Host and Origin (`lakana_server.browser_guard.BrowserGuard`, part 1b).** A pure ASGI
  middleware, outermost and present only with the interface on, defends against DNS rebinding
  and cross-site requests before any route, credential or body is looked at. Order: (1) a
  request whose first `Authorization` header is `Bearer <credential>` skips the cookie test and
  the Origin rule, never the Host check of pages and sign-in routes (see below; any other
  `Authorization` is checked like none); (2) *browser traffic* is a path of the interface (not
  `/api`, `/v1` or below, `/healthz`, `/readyz`, nor `/metrics` while the metrics are on; any other spelling, such as `/API/...` or
  `//api/...`, counts as the interface's), a request with a session cookie (any name starting
  `lakana_session` or `__Host-lakana_session`, any letter case), or `/api/v1/sign-in/...`;
  anything else passes; (3) browser traffic needs exactly one `Host`, equal without letter case
  to one of `Settings.allowed_host_headers()` (the public `host[:port]` as browsers send it; on
  `localhost` also `127.0.0.1:<port>` and `[::1]:<port>`; plus `LAKANA_UI__ALLOWED_HOSTS`),
  else 421 `host_not_allowed`, which never repeats the `Host`; (4) a GET or HEAD of a page at
  `127.0.0.1` or `[::1]` is sent (308, `no-store`) to `localhost`, the location built from
  `public_origin()` and the decoded, re-encoded path, never from `Host` or the raw request
  target; (5) every method but GET, HEAD and OPTIONS needs exactly one `Origin` equal to
  `public_origin().origin`, or no `Origin` and `Sec-Fetch-Site: same-origin` (`same-site` is not
  enough: on loopback other ports are the same site), else 403 `origin_not_allowed`. A WebSocket of
  browser traffic always needs the Origin and is closed (1008) otherwise. **Why the Host check is
  scoped:** engines, CI and the Compose worker reach open non-browser routes (`/v1/config`,
  `/api/v1/auth/oidc/token`) by internal names (`server:8000`) without a credential; DNS
  rebinding only matters where a page, a cookie or a sign-in route is involved, and a rebinding
  page cannot hold a real token. **A Bearer header does not skip the Host check** of pages and
  sign-in routes: a rebinding page is same-origin with its own name, so it can add a fake
  `Authorization: Bearer x` without a preflight and would otherwise reach the open sign-in routes
  at any name. A Bearer only skips the cookie test of (2) (the Bearer wins over the cookie) and
  the Origin rule (5) (a cross-site page cannot send it without a CORS preflight, which no route
  answers; `lakana server start --local` posts to a sign-in route with a token and no `Origin`).
  Ordinary API routes with a Bearer pass at any name, as the Compose worker calls them.
  `LAKANA_UI__PUBLIC_URL` refuses an IP address (also `127.1`,
  `0x7f.0.0.1`: a last label that is a number), a path, query, fragment, user name, trailing dot
  or non-ASCII name, and, with the interface on, plain `http://` off `localhost`. A reverse proxy
  must pass the browser's `Host` with its port (nginx `$http_host`; the default `$proxy_host` gets 421, and `$host` drops the port). The guard uses only the
  `Host` header, so an absolute-form request target (`GET http://localhost:8000/`) does not
  change the decision. No CORS headers are sent on any route. `test_browser_guard.py` tries other
  ports, letter case, trailing dots, other loopback spellings, a fake Bearer, missing and repeated `Host` and
  `Origin`, `Origin: null`, absolute-form targets and path prefixes.
- **Covered end to end:** the mocked Playwright suite runs against `vite preview`, but
  `npm --prefix ui run e2e:server` (`ui/e2e-server/`) starts a real lakana-server on port 4174 and
  drives the sign-in in a browser: the secret leaves the address bar, the cookie's flags, the
  127.0.0.1 redirect, a cross-origin POST refused, a used link, passkeys with a virtual
  authenticator, and the local link's automatic sign-in (the server runs with
  `LAKANA_UI__LOCAL_SIGN_IN`) with every Back and Forward step free of the secret. Chromium runs
  per pull request (CI `ui (e2e server, N/2)`); Firefox and WebKit nightly (`canary.yml`). Not covered: HTTPS
  (`__Host-` cookie), a reverse proxy, a second origin's passkey, and the CLI side of
  `lakana server start --local` (opening the browser).
  `packages/lakana-server/tests/test_ui_real_build.py` still checks the policy header and every
  file the page loads without a browser.

## Sign-in: links, sessions, passkeys (M7 1b)

Design: `docs/superpowers/specs/2026-11-08-m7-part1b-sign-in-design.md` ("Decided rules" win).
Core: `lakana_core.identity.sessions`; server: `lakana_server.browser_session`,
`lakana_server.deps.get_principal`, `api/platform/sessions.py`, `api/platform/sign_in_settings.py`.

- **A session is the fourth credential of `get_principal`** (after a PAT, a task token and a CI
  token), so authorization, deactivation, break-glass rules, the body limit
  (`AuthenticateFirstRoute`), the failed-sign-in limiter and the sign-in audit window apply
  unchanged: no route has a session-specific branch. The returned `PrincipalRef` carries
  `credential="session"` and a `SessionContext`. The session's row is read on every request
  (`SessionService.verify`), so sign out, sign out everywhere, an administrator ending sessions
  and deactivation take effect on the next request; deactivation ends the rows in its own commit
  (`PrincipalService.deactivate_principal`). An ended session answers 401 `session_ended` with
  `reason` (`idle`, `lifetime`, `sign_out`, `ended_by_admin`, `deactivated`, `token_revoked`, ...)
  and "Sign in again". A refused cookie is audited as `AUTHENTICATION_FAILED` through
  `auth_audit_limiter`, with `credential: session` and the cookie's key id; a success through
  `sign_in_audit_limiter` keyed `("session", key_id)`. `test_session_parity.py` holds parity
  two ways. Statically, no module under `lakana_server/api/` reads a principal's `.session`,
  `.credential` or `.token_id` except those in `CREDENTIAL_READERS`, each tied to operations
  in `CREDENTIAL_SPECIFIC_ROUTES` (today only `api/platform/sessions.py`); core rules that look
  at the session (`require_step_up`, the passkey ceremonies) are outside this guard and tested
  in core. The passkey bodies' `credential` field is `answer` in Python (alias `credential`), so
  the guard stays strict. The four session-bound ceremony routes (step-up options and answer,
  passkey registration options and answer) are in `CREDENTIAL_SPECIFIC_ROUTES`: a token gets
  409 there by design. Dynamically,
  every other `/api/v1` operation of the running app is sent once with a session and once with
  the same person's token, from the same database state (snapshot and restore), with path
  parameters naming real objects of the person (environment, namespace, table, the person) and
  a minimal body and query built from the OpenAPI document; status, body (ids, times, key ids
  and new token texts normalised) and `Set-Cookie` must match. About 149 of 154 cases run
  their handler (`test_most_cases_reach_their_handler` requires nine in ten). What it does not
  prove: the person holds ADMIN with a fresh passkey touch, so it does not compare a
  non-administrator's refusals or a session without step-up, and a handler path the minimal
  request does not reach is unseen. Each exception list (`CREDENTIAL_SPECIFIC_ROUTES`,
  `STATEFUL_READS`, `OPEN_OPERATIONS`) carries its reason and a test fails when an entry no
  longer exists.
- **Any `Authorization` header wins, valid or not.** With one present, the cookie is not read
  and no CSRF token is asked for; an invalid Bearer beside a valid cookie is 401, never the
  session's principal (`test_any_authorization_header_never_falls_back_to_the_cookie`).
  `BrowserGuard` skips its cookie test and the Origin rule only for a Bearer header.
- **The cookie.** Value `<key_id>_<secret>`; only the secret's SHA-256 is stored and no REST
  answer carries it or its hash (`SessionOut`, `BrowserSessionOut`, tested). `HttpOnly`,
  `SameSite=Strict`, `Path=/`, no `Domain`. Over HTTPS `Secure` and the name
  `__Host-lakana_session`; over plain HTTP (only on `localhost`) `lakana_session_<port>` without
  `Secure`, because cookies do not separate ports: the port in the name keeps two local servers
  from overwriting each other's cookie by accident. Every program serving another `localhost`
  port receives the cookie and can set it; the CSRF token below makes the cookie alone
  worthless, so it can sign the person out but not act as them (residual in
  `docs/security/threat-model.md`, "Browser sessions (M7 1b)"; local mode is for single-user
  machines, the user docs say so). `__Host-` closes the rest over HTTPS. `read_session_cookie` reads it only below `/api/v1/` (never on the
  Iceberg REST routes, pages or `/healthz`) and never with `LAKANA_UI__ENABLED=false`; every
  `/api/v1/sign-in/*` route then answers 409 (`require_interface`). A presented id is never
  adopted: only a sign-in creates a session, with a fresh id, and ends the one it replaces.
- **CSRF: a second random secret of the session, on every cookie request.** `SessionService.start`
  draws it (`secrets.token_urlsafe(32)`, unrelated to the cookie) and stores only its SHA-256
  (`browser_sessions.csrf_hash`); only the same-origin sign-in responses return it
  (`POST /api/v1/sign-in/links/redeem`, which the local auto sign-in uses too, and
  `POST /api/v1/sign-in/passkey`), never `GET /api/v1/sign-in/session`. The UI keeps it in `localStorage`
  (`lakana.csrf`, `ui/src/api/client.ts`), which is per origin and so per port, unlike cookies;
  a new tab of the origin reuses it, sign-out and any 401 remove it (unless another tab stored a
  newer one). Every cookie request, whatever its method, needs it in `X-Lakana-CSRF`
  (`check_csrf`, constant time), else 401 `csrf_refused` naming "Sign in again"; it is checked
  before the session's row is used, so a refused request never extends the session. A cookie
  that names no session falls through to the plain 401. The same rule over HTTPS (one code path;
  over HTTPS it is defence in depth). The redeem route counts the browser as signed in (local link
  refused, 409) only with the cookie *and* its token: a cookie the page cannot use is no
  session. A CSRF or token-only refusal is audited as `AUTHENTICATION_FAILED` with
  `reason: csrf` or `token_only_route`, rate-limited like any failed sign-in. Double-submit
  would not hold: on loopback, other ports are the same site and receive the cookie. Together
  with `SameSite=Strict` and the guard's Origin rule this is defence in depth.
- **Token-only routes.** `POST /api/v1/task-tokens` refuses the cookie (403 `token_only_route`,
  `deps.TOKEN_ONLY_ROUTES`, matched on the route template): minting a task token from a browser
  would put a token in the interface. `DELETE /api/v1/task-tokens/{key_id}` is no longer in the
  set (M7 part 7): revoking puts no token in a browser.
- **Background polls do not keep a session alive.** A request with `X-Lakana-Background: 1`
  never extends the idle timeout; `last_seen_at` is written at most once a minute otherwise.
- **Ending other people's sessions and changing the session lengths** need the ADMIN role and,
  from a browser, step-up (`require_step_up`: a passkey touch within 15 minutes); each ended
  session is audited with the administrator as actor and the person as subject. Listing or
  ending another person's sessions checks the ADMIN role before the name is looked up, so a
  non-administrator gets 403 for every name and learns none. The lengths live in the database
  (`GET`/`PATCH /api/v1/settings/sign-in`, in minutes), never in the environment.

### Links: setup, invite, recovery, local

Core: `lakana_core.identity.links` (`LinkService`, `is_operator`, `refuse_automation`,
`name_unavailable`), `lakana_core.identity.notices`; server: `api/platform/sign_in.py`,
`invites.py`, `recovery_links.py`, `sign_in_notices.py`.

- **A link is `<public address>/sign-in#l=<public id>&s=<secret>`**, always built from
  `Settings.public_origin()`, never from a request. Both halves travel after the `#`, so no
  request line, access log or `Referer` carries them. Only the secret's SHA-256 is stored and
  compared in constant time; `IssuedLink` leaves the URL out of its `repr`; no audit event
  holds the secret, its hash or the URL (tested). The public id is a lookup key, not a secret.
- **Opening a link never uses it.** `POST /api/v1/sign-in/links/describe` takes the public id
  only and shows "Sign in as X"; `POST /links/redeem` with both halves uses it. Both need no
  credential (the link is the proof), are Host- and Origin-checked by `BrowserGuard`, answer
  409 with the interface off, and audit a refusal as `AUTHENTICATION_FAILED`
  (`credential: link`, the public id) through `auth_audit_limiter`. A wrong secret answers
  exactly like an unknown public id (410, `state: unknown`), so a secret cannot be probed
  against a known id; a used, expired or withdrawn link answers 410 with that `state` and the
  next step.
- **Single use is one conditional update** (`UPDATE … SET used_at = now WHERE used_at IS NULL
  AND withdrawn_at IS NULL AND expires_at > now RETURNING`) in the transaction that also
  creates the invitee's account and the session; any other failure after it rolls all of it
  back, so the link stays usable. Two concurrent uses: exactly one wins (SQLite file test, and a
  Postgres two-connection test for each of the four kinds). Withdrawing shares the `used_at IS NULL` guard, so a link is used or
  withdrawn, never both. Expired means `expires_at <= now`. Lifetimes: setup and local 10
  minutes, recovery 1 hour, invite 7 days.
- **Links are for people.** `refuse_automation` is the first call of every `issue_*`: a task or
  CI token and a service account's token never issue a link (and never start a session).
- **The operator** is the holder of the bootstrap PAT itself: `is_operator` needs
  `credential == "pat"`, a `token_id` naming an unrevoked, unexpired PAT with `bootstrap = true`
  owned by the caller, and the caller named `LAKANA_BOOTSTRAP__ADMIN`. A PAT an administrator
  issues for the bootstrap principal, even one named `bootstrap`, a session and every other
  token are not. Only the operator issues the setup link (only while the bootstrap principal
  has no passkey at all) and a recovery link for an administrator: anyone who holds ADMIN now
  (`active_instance_admin_ids`) or ever held it, directly or through a group
  (`Principal.held_admin`, set by `mark_admin_holders` in `GrantService.grant` and
  `GroupService.add_member`, never cleared, backfilled by migration 0070 from grants and audit
  rows). An ordinary administrator gets 403 naming `lakana recovery create <name>` where the
  server runs, at issue and again at use, so revoking ADMIN first does not get around it.
- **Recovery** is for another person (oneself: "use Add passkey"), except that the operator
  may recover the bootstrap principal itself, which has no other way back in. Issuing an invite
  or a recovery link needs the ADMIN role and, from a browser, step-up. A new recovery link
  withdraws the person's previous open one. Using it deletes the person's passkeys, ends every
  session (`reason: recovery`) and writes a sign-in notice (`recovery_used`) for the person and
  every active administrator, in the same transaction.
- **Invites** create a new USER with no grants when used (the administrator confirms the person
  before granting roles). The name is refused, compared with `str.casefold`, when any principal
  (active or deactivated) or another open invite has it, and for the bootstrap name; the open
  invite reserves it (`sign_in_links.reserved_name`, unique), and principal creation
  (`create_principal`: `POST /api/v1/principals`, `lakana principal create`, access apply)
  refuses such a name too (F25). Names are compared by `name_key`: NFKC, case fold, NFKC
  (Unicode's `NFKC_Casefold` for identifiers), so fullwidth and ligature twins collide; a name
  with a control (`Cc`) or format (`Cf`: zero-width, soft hyphen, direction marks) character,
  or starting with a combining mark, is refused (422, `invisible_character_problem`).
- **Rules are re-checked when a link is used**, in its claiming transaction: a setup link fails
  once the bootstrap account has a passkey; a local link fails on a server no longer in local
  mode; a recovery link fails when its person holds or has
  held ADMIN by then (`held_admin`), unless the operator's bootstrap PAT issued it (recorded in `source_pat_id`);
  an invite fails when its name was taken meanwhile; an invite or recovery link fails when its
  issuer is gone, deactivated or no longer holds instance ADMIN (`_check_issuer`, reasons
  `issuer_gone`, `issuer_deactivated`, `issuer_not_admin`; the operator's links too, and an
  operator-issued recovery also needs the bootstrap PAT unrevoked and unexpired); a setup link
  records the operator's bootstrap PAT (`source_pat_id`) at issue and fails once it is revoked,
  expired or not recorded (`_operator_token_lapse`, reasons `operator_token_revoked`,
  `operator_token_expired`, and `operator_token_not_recorded` for a link issued before setup links
  recorded the token, with its own sentence; 403 naming `lakana sign-in setup-link`, #520). Each such link is then withdrawn (audited
  with the reason, gone from the open lists) and the error names the next step (an
  administrator's recovery: `lakana recovery create NAME`; an invite: `lakana invite create`).
- **A local link** (`POST /api/v1/sign-in/local-link`) exists only with
  `LAKANA_UI__LOCAL_SIGN_IN` (404 otherwise), is minted with the person's own PAT (never a
  session), records that PAT, and its session ends when the PAT is revoked or expires
  (`token_revoked`, tested over HTTP). It signs in without a passkey touch (the token holder
  could do everything the session can), so its session has `needs_passkey = false` and only
  *offers* a passkey. It is never used while the browser presents an open session (409; the
  link stays usable), so a page cannot sign a signed-in person in as someone else.
- **Reactivation and deactivation.** Deactivating a person withdraws their open links in the
  same commit, and also the open invites and recovery links they issued; revoking an instance
  ADMIN grant and leaving a group that holds one do the same for everyone left without ADMIN
  (`lakana_core.grants.service.withdraw_links_of_lapsed_issuers`, audited per link). Deleting a
  group needs its grants revoked first, so that path goes through the revoke; reactivating the bootstrap principal (`bootstrap_if_needed`) removes its
  passkeys, ends its sessions (`reactivated`) and withdraws its links.

### Passkeys (WebAuthn) and step-up

Core: `lakana_core.identity.passkeys` (`PasskeyService`, `needs_passkey`), library `webauthn`
3.0.1 (BSD-3-Clause; it brought cbor2 MIT, pyasn1 BSD-2-Clause, pyasn1-modules BSD, pyOpenSSL
Apache-2.0); server: `api/platform/sign_in.py` (passkey sign-in, step-up),
`api/platform/passkeys.py` (list, add, remove), `deps.get_principal` (the passkey-first rule).
Tests use a software authenticator (`scripts/test_support/webauthn_test_helpers.py`: a real
ES256 key, chosen origin, RP id hash, UV/UP flags and counter); the verification is never mocked.

- **Parameters.** RP id = host of `Settings.public_origin()` (never an IP; `localhost` locally);
  the origin is compared exactly, port included, with `public_origin().origin`, never with
  anything from the request. `userVerification: required` and checked
  (`require_user_verification=True`); `residentKey: required`; `attestation: none`;
  `allowCredentials` empty on sign-in, so no name is asked before the touch. Each passkey stores
  the RP id it was registered for; one of an earlier public address is not usable
  (`usable_here: false`, refused at sign-in with the next step: a recovery link).
- **Challenges** last 5 minutes (`CHALLENGE_LIFETIME`, expired at `expires_at <= now`) and are
  used up *before* the answer is checked, so a failed answer burns one.
  - Registration and step-up challenges are 32 bytes from `os.urandom`, rows of
    `webauthn_challenges` bound to the (authenticated) browser session, consumed by one
    conditional update; each insert deletes the expired rows.
  - **Sign-in challenges are stateless** (`sign_challenge` / `open_challenge`): version, a
    32-byte random nonce and the expiry, with an HMAC-SHA256 over the purpose (`sign_in`), the
    RP id and those bytes. Nothing is stored when one is issued, so no flood of anonymous option
    calls can grow a table or push out the challenge a person is answering (a cap on open rows
    could: a /48 rents cheaply). On an answer the challenge is checked first, in constant time:
    signature, purpose, RP id, expiry and that the ceremony id is the nonce's; then the nonce is
    inserted as used (the ceremony id is the primary key, so a replay fails on it) in the
    transaction that deletes expired nonces. Storage grows only with answered attempts, which
    need an issued challenge, for 5 minutes.
  - The key is 32 random bytes in `instance_settings` (`sign_in.challenge_key`), created on
    first use: every server process and replica accepts a challenge another issued, and a
    restart does not break a sign-in in progress (a per-process key would fail behind a load
    balancer). It is never logged or returned; a database reader could forge a challenge, which
    still needs a passkey's signature to sign in. A challenge whose expiry is later than now +
    5 minutes + `CLOCK_SKEW` (30 s) is refused, so a forged one never outlives five minutes.
  - **Rotating the key**: delete the row (`DELETE FROM instance_settings WHERE key =
    'sign_in.challenge_key';`); no restart is needed, since each request reads the key, and the
    next options call creates a new one. Challenges issued with the old one stop working at once (a person mid-sign-in
    clicks "Sign in" again); sessions and passkeys are unaffected. Do it after anyone may have
    read the database.
  - `POST /api/v1/sign-in/passkey/options` is limited per client address (IPv6: per /64,
    `client_bucket`) by `LAKANA_UI__PASSKEY_OPTIONS_PER_IP_PER_MINUTE` (default 60) and per
    network (IPv4 /24, IPv6 /48, `network_bucket`) by
    `LAKANA_UI__PASSKEY_OPTIONS_PER_NETWORK_PER_MINUTE` (default 240); 429 with
    `Retry-After: 60`. Everyone behind one NAT shares a bucket, and behind a reverse proxy
    without `LAKANA_TRUSTED_PROXIES` every browser is the proxy's address, so one client could
    use up the limit for all: the settings reference says so.
  The two open routes read at most 16 KiB (`OPEN_BODY_LIMIT`, checked before FastAPI decodes
  the body) and are Host- and Origin-checked by `BrowserGuard`.
- **Library workarounds.** `py_webauthn` does not compare `userHandle`: the service requires it
  and compares it with `principals.webauthn_handle` (32 random bytes per person, never the
  name) in constant time. Its counter check raises the same exception as a bad signature, so
  the service passes a stored count of 0 and applies the clone rule itself after the signature
  verified: `if not (stored == 0 and new == 0) and new <= stored` the passkey is disabled
  (`disabled_reason = possible_clone`), every session of the person ends (`reason:
  passkey_copied`; nothing records which passkey a session began with, so all go), it is
  audited `PASSKEY_DISABLED` (with `sessions_ended`) and a notice ("a copy of a passkey was
  detected; it is disabled and every session of NAME was ended") goes to the person and every
  active administrator; the attempt is refused. This is a detected clone, not the removal of a
  last passkey, which by the spec ends no session. A forged assertion with a low
  counter is refused by the signature and can never disable a passkey (tested). Two zero
  counters (synced passkeys) are accepted. The new counter is written by a conditional update
  on the counter just read, so of two uses at once only one passes. A `clientDataJSON` with
  `crossOrigin: true` or a `topOrigin` (our page framed by another site) is refused, at
  registration and assertion alike; checks that would name the account run only after the
  signature verified or do not name it.
- **Registration.** Only from a browser session (a token gets 409) and only for one's own
  account. Allowed with step-up, or for a person without a usable passkey within 15 minutes
  (`FIRST_PASSKEY_WINDOW`) of a setup, invite, recovery or local sign-in. A local-link session
  never adds a second passkey. A credential id stored for anyone is refused (409). It counts as
  a touch; a passkey added outside the first window leaves the person a `passkey_added` notice.
- **The passkey-first rule.** A session that began with a setup, invite or recovery link while
  its person has no usable passkey may only use `deps.PASSKEY_FIRST_ROUTES` (register a
  passkey, read its own session, sign out); every other `/api/v1` operation answers 403
  `passkey_required` naming the next step (tested over every operation of the running app). The
  parity test's session began with a passkey, so it is unaffected.
- **Step-up** (`require_step_up`, `STEP_UP_WINDOW` 15 minutes) is enforced in core for session
  credentials. `POST /api/v1/sign-in/step-up` accepts only a passkey of the signed-in person
  (another person's valid passkey: 403 `passkey_refused`, no touch). **Token (Bearer) requests are
  not session-bound and step-up does not apply to them**: a token is not a browser session, and
  its holder could do the same with the CLI. In-session ceremony failures are 403
  (`passkey_refused`) so the interface keeps its session; a failed passkey sign-in is 401 and
  audited as `AUTHENTICATION_FAILED` (`credential: passkey`, nothing of the answer).
- **The step-up actions** (the spec's core set: whatever hands out access). A session whose
  last touch is older than 15 minutes gets 403 `step_up_required` ("Confirm with your passkey and
  try again"); a token never does, because it has no session. `require_step_up(p)` is called in
  the core service right after authorization, so a route and the access file's apply share it.
  It measures the touch against `SessionContext.verified_at`, the session service's clock when
  the request's session was read (the app clock in the server), so a test that moves
  `app.state.clock` ages a touch for every route alike:
  - API tokens and the accounts they act for: `POST /api/v1/principals/{name}/tokens` (personal
    and service-account tokens, one's own included), `POST /api/v1/principals` (a new service account is the first
    step to a token for it), `DELETE /api/v1/principals/{name}` (deactivating a person);
  - rights: `POST /api/v1/grants`, `DELETE /api/v1/grants/{grant_id}`,
    `PUT|DELETE /api/v1/groups/{name}/members/{principal_name}`, `DELETE /api/v1/groups/{name}`
    (removes its members' rights), `POST /api/v1/access/apply`; row filters and column masks
    (`POST`, `DELETE`), because removing one widens what a person reads; CI trust rules (`POST`,
    `PATCH`, `…/enable`, `…/disable`, `DELETE`), because a rule lets a CI job act as its service
    account; `PUT /api/v1/environments/{env}/deployments/{repo}/run-as`, because every run of the
    deployment then writes with that account's rights (clearing it removes rights: no step-up);
  - credentials and sources: `POST /api/v1/environments`, `PATCH /api/v1/environments/{name}/storage`
    (where data goes and with which storage credentials), `PATCH /api/v1/environments/{name}`
    (protection decides who may write there); secrets in an environment: create, rotate
    (`PATCH`) and `PUT …/secrets/{secret_name}/use` (binding hands the value to code);
    connections: `POST`, `PATCH` (their credentials and address); package indexes and
    repositories: `POST`, `PATCH /{name}` (where code and packages come from);
  - irreversible erasure: `POST /api/v1/environments/{name}/purge-rows` (#261), which removes a
    deleted environment's rows and with them the only record of where its files are; nothing
    restores it;
  - dropping data (M7 part 3b): `DELETE …/namespaces/{path}/tables/{name}` with or without
    `purge` (the undo period is no defence against a stolen browser that also purges),
    `DELETE …/artifacts/{name}` and `DELETE …/artifacts/{name}/versions/{version}` (neither can
    be undone), `DELETE /api/v1/environments/{env}/namespaces/{path}` (revokes the grants bound
    to it). The check sits in core (`CatalogService.drop_table`, `drop_namespace`,
    `ArtifactService.drop_artifact`, `delete_version`) right after `authorize`, before the guard,
    the lookup and the git-owned refusal, so a stale session learns nothing about the object.
    The Iceberg REST `DELETE` of a table or namespace calls the same methods, but a session
    cookie is read below `/api/v1/` only, so its callers are always tokens and never asked.
    Undrop and maintenance ask for no touch: they bring data back or tidy it;
  - purging an environment (#619): `DELETE /api/v1/environments/{name}?purge=true`, for a live
    environment and for one already deleted (both make every file due now, and nothing restores
    it). `CatalogService.delete_environment` calls `require_step_up` right after `authorize` and
    before it locks or reads the row, so a stale session changes nothing and learns not even
    whether the environment exists. Without `purge` no touch is asked: `restore` undoes the
    deletion. The harness key is the route; its case sends `?purge=true`, and
    `test_a_stale_session_deletes_an_environment_without_purge` pins the other half;
  - deleting leftover directories (#735):
    `POST /api/v1/environments/{name}/orphaned-locations/delete` deletes table directories older
    releases left without a record, and nothing restores their files.
    `CatalogService.delete_orphaned_locations` calls `require_step_up` right after `authorize`
    and before the storage is walked, so a stale session deletes, reads and audits nothing.
    Finding them (`GET …/orphaned-locations`) deletes nothing and asks for no touch;
  - sign-in: `POST /api/v1/invites`, `POST /api/v1/principals/{name}/recovery-link`, adding a
    passkey (`POST …/passkeys/options`), removing one, ending another person's sessions
    (`DELETE /api/v1/principals/{name}/sessions`), `PATCH /api/v1/settings/sign-in`.

  `STEP_UP_ROUTES` in `packages/lakana-server/tests/test_step_up_routes.py` is this list as a
  test: each route refuses a session touched 16 minutes ago and succeeds after a touch and for a
  token. Every other write of `/api/v1` sits in `NO_STEP_UP` with a one-line reason, so a new
  write route fails the test until it is placed. The rule: step-up when a write changes who or
  what can act or read (identities, rights, run-as, CI trust), handles credentials or secrets, or
  changes where code or data come from or go, irreversibly erases catalog records, or drops data
  (a table, an artifact, an artifact version, a namespace, a rebuild, an environment purge,
  leftover directories); none for removing access (revoking a token, withdrawing a link,
  deleting a secret, clearing run-as), for operating on existing work under one's own rights
  (runs, queries, deploys of a registered repository, jobs, table data,
  descriptions, maintenance, a webhook test), or for a new empty group. Deleting an environment
  without `purge` is a data operation undone with restore and asks for no touch; with `purge` it
  is a drop of every table and asks (#619). The
  passkey registration answer needs no touch of its own: it answers the challenge of the step-up
  options route. Minting a task token is absent: the route is token-only
  (`TOKEN_ONLY_ROUTES`) and a session never reaches it; revoking one is in `NO_STEP_UP` (it
  removes access). The parity test's session has a fresh
  touch, so session and token still answer alike there.
- **Removal** needs step-up; nobody removes their own last passkey that works at this address
  (one of an earlier public address does not count; 409: add another, or
  ask for a recovery link); an administrator removing another person's passkey ends all that
  person's sessions (`reason: passkey_removed`). No answer carries a public key or credential
  id; neither the browser's answer nor a challenge is logged (tested with `caplog`).

### Residuals of sign-in

- **A link is a bearer secret for its lifetime.** Whoever reads it (a forwarded mail, a shared
  screen) can use it once until it expires or is withdrawn; lifetimes are short except the
  invite's 7 days, and an administrator lists and withdraws open invites and recovery links.
- **The READ COMMITTED window in `SessionService.verify`.** On Postgres, a request that read
  the session row just before a concurrent end (sign out, deactivation, recovery) commits may
  still be served once; the next request fails. Ending is one conditional update, so the end
  itself is never lost or doubled.
- **Passkeys act through the page.** A hostile browser extension or an XSS in the interface
  acts as the page: it can run a ceremony the person then confirms with a touch. Another
  process of the same OS user can read the browser's profile, cookies and `localStorage`
  included, and act as the person. On loopback every other `localhost` port receives the
  non-`Secure` local cookie but not the CSRF token, so it can sign the person out, not act as
  them (see "The cookie"); local mode is for single-user machines.
- **A deploy needs no fresh touch.** `POST /api/v1/environments/{env}/deploys` is in
  `NO_STEP_UP` (`test_step_up_routes.py`): registering the repository's source and binding the
  run-as account need step-up, but a deploy afterwards does not. A stale session (a browser
  left signed in) of a person with DEPLOY can therefore run any branch or tag of the registered
  repository as the bound account, until the session's idle timeout or lifetime ends it.
- **The local sign-in link on a command line.** `lakana server start --local` opens the local
  link (`http://localhost:<port>/sign-in#l=…&s=…`) directly in the default web browser
  (`webbrowser`, on a daemon thread; never on Linux without a display or with a terminal
  browser), so the system's http handler opens it. The secret is therefore on the browser
  command line of `xdg-open` on Linux and, when that starts the browser fresh, of the browser
  process for as long as it runs (by then the link is used or expired); on macOS it goes to
  `osascript` on standard input, on Windows to `os.startfile`, so neither has a command line
  with it. Other OS users of the machine can read it in the process list. The link works once and only for 60 seconds
  (`LINK_LIFETIMES["local"]`), the page removes it from the address bar and the tab's session
  history before its first request (`ui/src/sign-in/fragment.ts`, one `replaceState`; the router
  only replaces after it, so no Back or Forward step holds it: `e2e-server/sign-in.spec.ts` walks
  every step; the browser's global history still keeps the first address with the secret, in
  Chromium and Firefox alike, a residual in the threat model), and local mode is for a machine only one
  person uses. A terminal also gets the link printed (never a pipe or a file), which stays in
  its scrollback until it is used or expires. An earlier design handed the link over in a 0600
  `<data dir>/sign-in.html` instead: a `file://` URL goes to the `.html` handler (a mail program
  on some desktops) and a Snap or Flatpak browser cannot read the hidden data directory, so the
  browser ended signed out (2026-11-09). A start still removes such a leftover file.
- **A pre-upgrade bootstrap PAT.** Migration 0069 marks as the operator's only unrevoked PATs
  named `bootstrap` owned by the bootstrap principal. A PAT an administrator issued before the
  upgrade for the bootstrap principal and named `bootstrap` would also be marked; revoke such a
  token after upgrading (`lakana token list admin`), or the next lockout recovery revokes it.

## Local files `lakana load` reads: a capped child process (#353)

A small Parquet or Arrow file can decode to far more than its size (one value repeated by a
dictionary or by shared prefixes, views over one buffer, pages a footer hides), and its metadata
can lie, so no estimate made before reading bounds what one batch takes. A hand-written parser of
Parquet page headers was tried and dropped: each review found a new way past it.

- `lakana.cli._capped.read` runs `load.read_file` for Parquet and Arrow in a child process
  (`sys.executable -I -m lakana.cli._capped`, no shell) with `RLIMIT_DATA` set to the child's
  `VmData` after its imports, plus twice the upload limit, plus `HEADROOM` (256 MiB; 768 MiB at the
  default limit). The rows come back as an Arrow stream on its stdout. The CLI's own process is
  never capped. Unlike the worker (below), the child reads one file and exits, so memory that does
  not shrink is no reason against `setrlimit` here.
- **Why `RLIMIT_DATA`, not `RLIMIT_AS`.** `RLIMIT_AS` counts reserved address space: glibc's
  64 MiB malloc arena per pyarrow thread and the memory-mapped Arrow file. A 10 MiB file of
  48 columns was refused on a 20-core machine, and an mmap failure surfaced as "could not read".
  `RLIMIT_DATA` (Linux 4.7 and later) counts private writable memory only. Measured, it passes
  with or without `MALLOC_ARENA_MAX` and at 128 threads; the bound is also tighter (the least that
  let a 248 MiB table pass was 352 MiB beyond the child's base, against 576 MiB under
  `RLIMIT_AS`).
- The child's memory is also made independent of the machine: the system allocator
  (`ARROW_DEFAULT_MEMORY_POOL=system`; mimalloc failed at random under a cap), `MALLOC_ARENA_MAX=2`,
  `OMP_NUM_THREADS` and both pyarrow pools set to `THREADS` (2) before the cap.
- A `MemoryError` in the child (exit 4), a child ended by a signal, and glibc's abort when a
  thread cannot get its thread-local memory (exit 127 with "cannot allocate memory" on stderr,
  told by its words because no type crosses a process) are the size refusal ("... larger than
  one upload may be (N) once read", exit 10). A `CliError` crosses as JSON on stderr (exit 3).
  Anything else, a loader failure with exit 127 included, is an unreadable file naming the child's
  last stderr line.
- Where `/proc/self/status` cannot be read, the child sets no cap (the residual below) instead of
  failing.
- `read_file` lets `MemoryError` through (`pyarrow.ArrowMemoryError` is also an `ArrowException`),
  so it is never reported as "could not read".
- Still in the parent, cheap and parser-free: the metadata estimate and batch size, a dictionary
  or view column measured from its values' lengths before it is decoded (the size checked is the
  size added), and nested columns refused before any row is read (from the Parquet leaves'
  repetition, which catches extension types such as tensors).
- **Residual:** only Linux (4.7 and later) enforces `RLIMIT_DATA`. On macOS and Windows the file is read in the
  CLI's process with only the in-process bounds, and a crafted file can still take far more memory
  than the limit. It only threatens the user's own CLI process; the server enforces its own limit.
  CSV, JSON and spreadsheets are read in the CLI's process: their file size is checked against the
  limit first, and text does not expand that way.

## Query limits: a hard time limit, a memory target, the worker's memory stop

`QueryLimitsConfig` (`LAKANA_QUERY_LIMITS__*`) bounds a query. Each query runs in a process of
its own (`lakana_worker.query_child`, started by `lakana_worker.query_process`; M5c3a).
`timeout_seconds` is **hard**: at the limit the worker sends `SIGTERM` to the child's process
group, the child interrupts DuckDB, and `kill_grace_seconds` (10) later the worker kills the
group. The same sequence, "ask, wait, kill", serves a cancel of the task run the query executes
for, a cancel request on the query run and the worker's drain (for an ad-hoc query; a task's
query is released at drain by its lease keeper). `memory_limit` and `threads` are
DuckDB's own settings inside the child, and `memory_limit` can still be overshot. The result caps
are checked by the worker on the batches as they arrive. The time limit, a cancel and a shutdown
cover the query, including the time the worker spends between two batches (they are noticed on
every read, and the read that ends the stream evaluates them one last time); once the stream has
ended normally, storing the result or committing the write is not interrupted.

The worker has one **hard** limit by default: `LAKANA_WORKER__MEMORY_LIMIT` (4GB, or 90
percent of the container's). `setrlimit` was tried and rejected: `RLIMIT_DATA` and `RLIMIT_AS`
count mapped memory, which does not shrink after a query, so ordinary work failed and a real hit
crashed the worker at random. Instead a watchdog thread (`lakana_worker.memory`) measures resident
memory five times a second: the worker plus its live descendants (query children, Python tasks,
`uv`, and the members of the sessions they led) on Linux; the
worker process only on macOS; nothing on Windows. Over the limit (Linux only) it first ends the query process that waits for a query (nobody's work; none is started again until it would fit) and measures again, also when one was just being started, since the kernel then shows the worker's memory twice for a moment. The watchdog's thread only signals it, and waits at most 1 s for a start under way and 2 s for the process to end; the holder's thread reaps it and removes its directory. Then it kills the largest consumer, a query child or a running Python
task (by the resident memory of its process tree), through the object that owns the process
(`query_process.REGISTRY`, `runners.TASKS`), which signals the process group it started and knows
whether it has reaped it (the kill and the reap take one lock), so a reused process id is never
signalled. No ask and no grace: memory is the one reason that cannot wait. A query so ended fails
with `out_of_memory`. A task so ended gets `StopReason.MEMORY` and its own thread records a
transient failure (`task_ended_message`) through the normal outcome path; the watchdog writes no
task row, except at the stop below. A task in its venv build is not registered and so not endable
(#48). The worker and what runs beside go on. The kernel detaches a killed process's address space at once (its size reads 0 within a
fraction of a millisecond, before the child is waitable), so the wait of at most `RELEASE_SECONDS`
(2 s, polling every 10 ms, no lock held) only matters when the kill does not take; then the
watchdog measures again. The watchdog notes the query runs in flight, and the claim of an ended task, before it kills, and
the stop records against those too: the killed thread can leave `ACTIVITY` before the stop (and a
stopping worker's task thread records nothing), so the run would otherwise stay `RUNNING`. The
updates are conditional (`RUNNING` rows; `record_attempt` on the claim), so what the thread already
recorded is left alone and nothing is recorded twice; an ended task is always recorded transient
there, never as the certain blame.

**When the worker's own memory is the cause** (`lakana_worker.own_memory`, #84), nothing beside it is
ended. The test is what frees more: the worker's own resident memory less its size at start and 128 MB, against
its largest consumer. The worker then stops as below, with two differences in what it
records. The attempt of a task that was not the only work is `RELEASED` (as in a drain, through `record_attempt` on the claim),
once per task run, counted by the start of the attempt's message, with a delay of 10 s; after that it is transient. So a task beside
other work stops workers at most once more than it has attempts. A task that was the only work counts at once. It gets the certain blame (`PERMANENT`)
only if nobody else can have used the memory: its work happens inside the worker (an SQL asset; `Activity.runs_apart` marks the others), the
worker served no other query or task since it began (`Activity.only_filler`), and it had not grown before that (`OwnBefore`). A read query with no task and no cancel
asked goes back to `QUEUED`, once: its `error_message` is the marker, and is cleared when it succeeds. Nothing that
may have written is run again. A worker over its limit at start exits before it takes work; one
that stopped for memory three times in ten minutes, whatever the cause, waits first, with its heartbeat running (`wait_before_work`; the times are in a file in `TMPDIR`,
opened without following a link).

A failing
relief falls through to the stop. Only if the total is still over
the limit, or nothing endable was running, it records `out_of_memory`
against the query runs and task runs in flight (after killing the descendants, so growth stops
first), and exits with code 75;
Docker or the local-mode supervisor starts the worker again. A burst between two checks is still
not seen. The Compose container's `mem_limit`
(no swap) is the backstop. This stops a worker that uses too much, the watchdog sees a spike only
at its next tick, and the child's process boundary is not a security boundary (see "The query
child" below). The Docker runner for Python tasks (M7b, #38; Kubernetes #34) is separate.
Never present any of these as a security boundary.

- Spilling is decided by the request, never by DuckDB's text. Local `file://` mode sends
  `spill = true`; every other mode does only when `LAKANA_QUERY_LIMITS__TEMP_DIRECTORY` is set, and
  else sets `max_temp_directory_size = '0KB'`, so a query over `memory_limit` fails with DuckDB's
  `Out of Memory Error: failed to offload data block …`, which the child words as "the query ran
  out of memory and cannot spill to disk" plus the advice.
- **The scratch directory** (`lakana_worker.spill.open_scratch`, #82). The worker refuses to start
  unless it exists, belongs to the worker's user and has no permission for anyone else. Each worker
  makes `lakana-worker-XXXXXXXX` in it and holds an exclusive `flock` on the file `lock` inside for
  as long as it lives; a starting worker removes exactly the directories whose lock is free. Process
  ids say nothing between containers, the lock does. `lakana-scratch.lock` is held while a worker sweeps and makes
  its own directory, so none is met before it is locked. A query's private directory lies in there.
- **What confines a query to it.** Allow-list mode, with `lock_configuration`: DuckDB opens the
  query's `temp_directory` and its `read_prefixes` and nothing else, so not another query's
  directory, its own `HOME`, or the worker's files (`test_scratch.py`, `test_allow_list.py`).
  DuckDB lets a statement open files in its own `temp_directory`; `reads_only` and the guard refuse
  every file reader and `COPY` before that.
- **The files hold rows before filters and masks apply**, so with object storage they are encrypted
  (`temp_file_encryption`; the key exists only in the child's memory). What a killed worker leaves
  is unreadable to anyone. Local mode does not encrypt: the tables lie in plain form too. A scratch directory on another disk then holds rows in plain form there.
- **How much.** `max_temp_directory_size` is DuckDB's own hard limit for the query. `Scratch.grant`
  lowers it to the worker's share: the free space and what running queries have written, less a reserve (a tenth of
  the disk, at most 10 GB), divided by the live workers of the directory. It is never more than the free space less the reserve
  and less what the running queries of every live worker may still write, also while workers come and go: each worker keeps its sum in
  `granted` in its own directory, and grants are decided under `lakana-scratch.lock`. A dead
  worker's sum (its lock is free) does not count. Other programs, and workers with another directory on the
  same disk, are not bounded. A lock held for 10 s, an unreadable note or a disk without inodes means
  no disk for that query; it then runs in `TMPDIR` without spilling. Only sizes `size_in_bytes`
  can read are accepted at start, so DuckDB is never given a limit (or none) that Lakana does not know.
- **Errors on a spill file** (any error that names the query's temp directory) are worded without the path
  and are `out_of_memory`; only what may pass by itself (too many open files) is transient.
- **Task containers never see it**: only the workers mount `query-scratch`
  (`test_only_the_workers_mount_the_temporary_files_of_queries`).
- The child has no log of its own, so DuckDB's text is not logged.
- The write deadline covers the whole streaming phase, including Parquet encoding and storage
  uploads inside `write_batches`, so a slow store can trip it while DuckDB is idle; the write
  message says so. The clock runs in the worker and is looked at on every read of the child's
  stream, so a consumer that is slow between batches cannot hide a timeout past its next read,
  the one that ends the stream included. Once the stream has ended normally, writing the last
  file and committing the snapshot are not interrupted.
- Each query gets a fresh `lakana-spill-*` private directory (the child's `HOME` and `TMPDIR`
  and its spill directory `tmp` are inside it), removed when the query ends. It lies under the
  worker's `TMPDIR`, or under its scratch directory when one is set and the disk has room.


**The statement length is bounded before anything parses it.** `QueryLimitsConfig.max_statement_chars`
(`LAKANA_QUERY_LIMITS__MAX_STATEMENT_CHARS`, 100,000) is checked at every entry of SQL text: `POST .../queries`
(a query and a write), the row-filter and column-mask `expression` of their create routes (all three through
`deps.check_statement`), and a SQL asset at deploy (`DeployLimits.statement_chars`, set from the same setting
in the worker's `main`). The parser's cost sits outside the query timeout; 30 MB of nested subqueries cost
19 s and 2.9 GB. A view is created from a stored write run or a deployed asset, so it has been checked at one
of those. A new route that takes SQL text calls `check_statement` before the service.

## Run principals (M5c1)

A run in a protected environment writes as `environment_deployments.run_as_principal_id`, never as
its trigger; `RUN` lets a principal start deployed code, not choose what it does or who it writes
as. Binding needs `MANAGE_ENVIRONMENT` and an active service account (`DeployService.set_run_as`),
and every bind, clear (of an existing binding; clearing an unbound deployment is a no-op) and
undeploy is audited in the same transaction. An unknown principal name and a non-service-account
answer with the same 404, so names cannot be enumerated. Undeploy deletes the pointer
and then checks for an active run in the same transaction; a run start locks the pointer with a
conditional no-op update (`DeployService.lock_deployment`), so the two serialize on Postgres and on
SQLite alike. It is refused as well while a deploy or rollback of the repository is queued or
running in the environment (#838): that deploy would otherwise deploy the repository again
afterwards, through `_swap_pointer(expected=None)`, without the binding. **Lock order:** a submit of
a deploy or rollback and an undeploy take the deploy-queue lock first (`_lock_deploy_queue`, a
Postgres advisory lock with two integer keys, `DEPLOY_QUEUE_LOCK_KEY` and 32 bits of a digest of
environment and repository; nothing else takes it), then the submit inserts its run and uses a CI
token's row, and the undeploy deletes the pointer (conditional on the version it read, so a deploy
that lands in between is not deleted: 409) and checks runs and deploy runs. On SQLite the submit's
insert and the undeploy's delete order them through the one writer lock. A deploy that reaches its
swap with no pointer after an undeploy was therefore queued after the undeploy committed, and it
goes ahead: it is a deploy someone asked for after the undeploy. The DELETE takes an optional
`expected_project_version_id` (409 when the pointer is elsewhere); without it any current version
is undeployed, as before. Pins: `test_undeploy_queued_deploys.py` and its Postgres module.

## Descriptions of tables and columns

| Action | Needs | Notes |
|---|---|---|
| Set or reset a table's or a column's description (`PATCH .../tables/{name}`, `PUT .../tables/{name}/columns/{column}/description`) | the table's owner (`Table.owner_id`), or `DROP_TABLE` on the table | There is no `MANAGE_TABLE` action; the manager's right is the existing `DROP_TABLE` (data engineer and admin roles). `DROP_TABLE` is in `TASK_TOKEN_ACTIONS`, so an unbound task token that holds it may describe, as it may drop; a bound one cannot. Both routes also need `READ_TABLE`, checked before anything is written (the answer is the table as the caller reads it; a column is also checked against the schema the caller may read). A refusal is `AUTHORIZATION_DENIED` as for any action. |
| Read | `READ_TABLE`, as the table itself | |
| Translated texts and labels: read, edit, deploy (#251) | as a description | Read only after `READ_TABLE` (`CatalogService.describe_table` authorizes before `translation_rows` is read; the listing describes only tables the caller may read). An edit in any language (`?lang=`, `--lang`) goes through `set_table_description`/`set_column_description`, so it needs the owner or `DROP_TABLE` and then `READ_TABLE` first, like a description; there is no separate action and no other write path to `text_translations` edits. The service validates everything `edit_translation` takes: subject and field are fixed by the call, the language is a canonical tag (an edit naming the table's main language goes onto the main-language edit, never a translation row), the column must be in the schema the caller reads, texts follow the deploy's `checked_text` rules (stripped; control, line separator and bidi characters refused; a description's `\r\n` and lone `\r` normalised to `\n` first, a label's refused) and `null` resets; an edit cannot add a language once the table has 50 besides its main one (`MAX_EDIT_LANGUAGES`; a deploy is bounded by its 50 files, `MAX_LANGUAGES`, and does not count edit languages, so a table holds at most 50 from files plus those edits added before). Every writer of a table's texts, an edit and the deploy sync alike, locks the table row first (`translations.lock_table`, `SELECT … FOR UPDATE`), so concurrent writers cannot lose a language from `text_languages` or delete an edit made meanwhile; an edit reads the rows unguarded and relists them, repairing a list that misses one. Pins: `test_an_edit_locks_the_table_row_before_it_reads_any_text`, `test_text_edit_race_integration.py`. A deploy's texts are compared with the project's own assets only and name only tables the project builds. `?lang=` and `Accept-Language` select among texts the reader may already see; they never widen what is read. |
| Set one's own language (`PATCH /api/v1/whoami`, `lakana me update`) | any authenticated person, for themself only | `PrincipalService.set_own_language` writes only the caller's own row; a task or CI token is refused (`403`, `a task or CI token cannot change its principal's profile; use a personal access token`), so a run cannot change its principal's profile. Not audited: a display preference that changes nothing anyone else sees. The tag is validated and stored canonically. |
| Read and change one's own interface state (`GET`/`PATCH /api/v1/principals/{name}/interface-state`: tour seen, Get started hidden, last update note seen) | any authenticated person, for themself only | `InterfaceStateService` (`lakana_core.identity.interface_state.require_self`): another name is `403` (`You can only read and change your own interface state.`), a task or CI token is `403`. Not audited, like the language. `update_note_seen` must be a release version `x.y.z` (ASCII digits, at most 64 characters) or `422`, and a refused `PATCH` stores nothing, and two first writes of one person at once both land (the second's insert, in a savepoint, finds the first's row and applies its fields to it); the interface therefore sends `tour_seen` in a request of its own, so a development build's version (`0.22.0.dev3+g…`) never keeps the tour from being recorded (pre-flight ruling H1). |
| Record and list what one opened recently (`POST`/`GET /api/v1/principals/{name}/recent`) | for themself only, as the interface state; recording needs the object to exist and be readable | `lakana_core.home.recent.RecentService`, `permits` only (nothing recorded): a table needs `READ_TABLE` (asked before the table is looked up), a job (`repository/job`) `READ_ENVIRONMENT`, a run `RUN` or `READ_ENVIRONMENT` (as the run's page), a query only its submitter while they still hold `SUBMIT_QUERY` there (the query page's rule; `READ_QUERY_TEXT` opens nothing here, so Home never lists a row whose page answers 404). A missing and an unreadable object get the same `404` (`No <kind> <ref> in <environment> that you can read.`). The list asks the same again for every entry and leaves out what fails, so a revoked grant or a dropped table removes the row with no `403` and nothing about it shown (pin: `test_recent_hides_an_object_the_person_can_no_longer_read`). At most 20 per person, a repeat within 60 s writes nothing; a control character in the environment or the reference is a `422`. Not audited. |

Audited in the same transaction (`TABLE_DESCRIBED`, `COLUMN_DESCRIBED`; `detail`: `table`, `column`, `language`, `label_language` (only when the label was edited in another language than `language`), `old_length`/`new_length` (description sent), `label_old_length`/`label_new_length` (label sent), `reset`); the text is never in `detail`. A deploy writes only `description_project` and the project rows of `column_descriptions`; it never touches an edit (`catalog/descriptions.py`). Pins: `test_descriptions.py`.

## A table's model and its references (#250)

| Read | Needs | Notes |
|---|---|---|
| `TableOut.model` (`GET .../tables/{name}`, the listing, `lakana table show`) | `READ_TABLE` on the table | `CatalogService.describe_table`, then `model_metadata.model_view`. A reference is shown only when `permits(READ_TABLE)` holds on its target's table scope, asked **before** anything is looked up; otherwise it is counted in `hidden_references`. So a missing and an unreadable target look the same to a reader without the right, and `target_exists` (`true`/`false`) is only ever computed for a target the reader may read. The `ref_<column>` check of a hidden reference is left out with it (its outcome and error say something about the target). A shown `ref_` result also passes `ReferenceCheckFilter.hides`, which asks about the target **the result's run** declared, as table health does: after a header points a reference at a new target, a result computed against the old one stays hidden from a reader of the new target who may not read the old one, until a run replaces it. A stored target that is not a table name is counted as hidden. |
| `TableOut.model.measures` | `READ_TABLE` on the table | `model_metadata.model_view`. A measure names only columns of its own table (`table_measures` rows, written only by a deploy, a rollback, a run's table creation, and restored by an undrop), so a reader of the table sees every measure, with no hidden count; a column mask hides values, not names, so a measure on a masked column is shown. The `measures` check reads only its own table and its pre-check texts name only that table's column and type. Pins: `test_model_view_shows_every_measure_with_its_id`, `test_a_measures_check_result_shows_while_the_header_declares_measures`, `test_a_reader_sees_every_measure_even_on_a_masked_column`. |
| `TermOut`, `TableOut.terms`, `ColumnOut.terms` (`GET .../terms`, `.../terms/{key}`, `lakana table show`; #375) | `READ_ENVIRONMENT` for a term; `READ_TABLE` per link's table | `glossary_read.GlossaryService` (`_links`). A link to a table the caller may not read is left out, never refused. **This differs from the `TableOut.model` rule above:** there an unreadable and a missing target look the same; here a link to a table that does not exist is shown as `missing` by the name the file gave, to every reader of the term, while a link to an existing table the caller may not read is left out. So a reader who knows the term's declared links (the file is in the repository) can tell an existing-but-unreadable table (link absent) from a missing one (link shown as missing). The decision log (Q8) accepted this. A term with all links hidden still shows its definition. `TableOut.terms` and `ColumnOut.terms` need the table's own `READ_TABLE` plus `READ_ENVIRONMENT`. The terms routes answer an environment the caller may not read as search does (an empty page; `404` for one term). The list's `q` (the environment search's term arm, `term_ids_matching`) is checked in two steps: a control, format or surrogate character or a line separator is a `422` **before** `READ_ENVIRONMENT` is asked (so it says nothing about the environment; its message carries no command-line hint, as a web screen shows it), while an empty or too long text is refused by the matcher **after** `READ_ENVIRONMENT`, so a caller without the right gets the empty page for it too. The matcher reads only the terms of the environment the caller may read. Pins: `test_a_reader_of_one_table_sees_its_links_and_not_the_others`, `test_a_search_text_is_checked_before_the_reader_is_authorized`, `test_a_search_text_with_a_control_character_is_refused`, the tests in `test_catalog_glossary_read.py`. |
| `?model_kind=` on the listing | as the listing | The filter runs on the described tables the caller may read; `require_model_kind` refuses anything outside `MODEL_KINDS` with one text. |
| `GET .../tables/{name}/references` | `READ_TABLE` on the table, checked first (403 before the lookup) | `CatalogService.table_references`, `model_metadata.references_view`. Outgoing as above (`hidden_outgoing`). Incoming rows are found by the table's current dotted name (`ix_table_references_environment_target`) and kept only when the caller may read the **source** table; the rest are counted in `hidden_incoming`, never named. |
| A reference's `at:` (#253) | as the references above | The deploy's `at:` rules (a history target without `at:`, `at:` on a target that does not keep history) are target problems: they carry `targets=(target,)` and the missing-target text as `withheld`, and the lookup describes only targets the deployer may read, so whether a table keeps history is never told to someone who may not read it. The valid-at pre-check's texts name only the checked table's own column and type; a target without `valid_from`/`valid_to` gets `REFERENCE_UNCHECKABLE`, which names nothing of it. `ModelReferenceView.at` is a column of the **source** table, shown only with a reference the reader may see (incoming rows too: `incoming_references` returns the `at` of each). |

**Generated reference checks everywhere else.** `runs/hidden_checks.ReferenceCheckFilter`
withholds a generated `ref_<column>` result (its outcome, `failing_rows` and `error`) from a reader
who may not read the reference's target, in `CatalogService.table_health` (`hidden_checks`),
`RunService.get` (each task's `hidden_checks`), `RunService.checks` and `RunService.list_checks`
(the page's `hidden`), and `submit_check_rows` answers such a check with `CheckNotInRunError`,
the text of a check the run does not have. The target is the one the run's project version
declared for the check (`CheckSpec.generated.target`); the right is asked by name before anything
is looked up, as for a reference. A result whose target cannot be told (no readable entry, or a
target that is not a table name) is shown only to a reader with READ_TABLE on the whole
environment. `key_*` and hand-written checks are not filtered. A task's `error_message`, in
`RunService.get` and in each attempt of `RunService.task_log`, goes through
`runs/check_message.message_for_reader`. The check phase stores, beside the message, the state it
was built from besides the results (`check_message_state`: the rollback, the kept note's facts, the
refusals, the branch); `check_message` is the one builder the worker and the reader's view share.
For a reader with a withheld result, the message is built again from the visible results only,
after the state was shown to give back the stored text from every result. The scheduler clears
the state whenever it writes another text (`store._apply_task`), and `record_attempt` stores the
pair together. When the state does not give back the text (an earlier attempt whose results were
counted again), or the visible results need another kind of message, the reader gets
`WITHHELD_TASK_MESSAGE`; a text without a state is shown only when it names no withheld check.
`test_check_message.py` proves, over every outcome, mode and state, that the reader's text is the
worker's own text from the visible results. The other texts that name a check (#385):

- **A table's notes.** `not_published_message` leaves out every result `hidden_checks.result_hider`
  hides (as if it did not exist; with none left it names no check), in `table show`'s
  `state_message` and in `NotPublishedError`. The kept note's check text is rebuilt by
  `kept.shown_kept_check` from the visible `keep` failures of `Table.kept_task_run_id`, after
  the failures (all, or those not refused a kept table, as `note_kept` chose) were shown to give
  back the stored `kept_check`; otherwise, or with none visible, the note names no check. Without
  the results (the run deleted), a text that names a `ref_` check names none. `result_hider`
  asks a person as `ReferenceCheckFilter` does; for a **task** (a run context or a task token) it
  hides every generated `ref_` check, because what a task is told (the K4 refusal of a kept
  table, a not-published refusal) lands in its own message and log, which every reader of its run
  reads.
- **The task's free-text log.** It is read by byte offsets, so it is one text for every reader:
  the worker writes a generated `ref_` check's line as `check ref_<column>: outcome withheld from
  the log; see lakana runs show RUN --env ENV` (`reference_check_log_line`, the same words for
  every outcome; `task_checks._check_lines`), and the attempt's `error:` line
  is `check_message.message_for_log`: the message rebuilt without any generated `ref_` result, or
  `log_withheld_message` when it cannot be. Hand-written and key checks are unchanged. A log
  written before this release keeps its lines.
- **Notifications** go to an endpoint, not to a principal whose rights can be asked:
  `payload.facts_for_run` leaves every generated `ref_` check out of `failed_checks` and sets
  `reference_check_failed`, which the messages say as `A reference check failed; see lakana runs
  show …` (`json`: `"reference_check_failed": true`, only then). They never carried row counts.
- **The `CHECK_FAILED` audit event** (and `TABLE_KEPT`, `TABLE_ROLLED_BACK`, which name checks)
  is unchanged: the log is read only with `READ_AUDIT_LOG` on the instance (`AuditService.query`),
  which only the instance `ADMIN` role carries, or a grant of that one action on the instance to a
  reviewer. Either reads every table's events instance-wide by design (the log is not filtered
  per table at all), so a check's name and row count there reveal nothing beyond what that reader
  already sees. Revisit if the audit log is ever opened per environment or per table.

Pins: `test_hidden_reference_checks.py` in lakana-core and lakana-server,
`test_check_message.py`, `test_notifications_payload.py`, and the worker's
`test_the_log_gives_a_reference_check_no_count_and_its_error_no_name`.

**A task's wait reason (#385).** `RunService._waiting` names an unfinished upstream task only
when the reader may read its table (`may_read_every`, by name, before anything is looked up, so a
missing table and an unreadable one look the same) and counts the rest in
`WaitReason.hidden_upstream` (`Waiting for upstream tasks: a and 1 table you may not read.`), as
the project-version view drops the edges from a table the reader may not read. `upstream_count` stays the
total. The run's task list itself still lists every task by its table (it always did; the edge is
what was hidden). Pins: `test_a_wait_reason_names_only_the_upstream_tables_the_reader_may_read`,
`test_runs_waiting.py`.

**A failed deploy's error (#385).** `error_message` reaches every reader of the environment, but
some issues tell of an object only the deployer may read. Each such `ProjectIssue` carries
`targets` and `withheld`, the line a missing object gets (empty when a missing one makes none):

- `projects/model.resolve_references`: every issue raised after the lookup described the target
  (its kind, its key, its columns, that it is an artifact, an ambiguous name, a name too long to
  store), and the run-principal refusal, which `resolve_model_references` passes in as
  `refusal` so that it sits at its reference's place in path/column order. `withheld` is
  `missing_target_message(raw)` for the first problem of a reference and empty for the others: a
  missing target makes one line.
- `DeployService._kind_issues`: a SQL asset reading an artifact, and a Python parameter that
  reads one (`table 'x' not found`, or empty for the case-only group), for an artifact that is
  not the project's own (its project version shows every reader its own); a clash of the asset's
  name with an existing table, view, external table or artifact (empty: a missing object makes
  no clash). `validate_checks_against_environment`: a check reading a catalog artifact
  (`table 'x' not found`, in the very place a missing table's line takes).

The worker stores `issues.withheld_lines` beside the text (`deploy_runs.error_withheld_json`:
each line's **position**, the line, its replacement, its targets), and `DeployService._view`
passes the text through `issues.error_for_reader` for a reader who is not the deployer
(`deploys._is_deployer`: `run.principal_id` with neither a CI nor a task scope, so the deployer's
own CI and task tokens get the outside reader's text, #452; pin
`test_a_ci_token_is_shown_a_failed_deploys_error_as_an_outside_reader_is`):
a line whose targets the reader may not all read is replaced **by position**, never by text (two
references to one target can make the same line), or left out when its replacement is empty;
with nothing left, the reader gets `WITHHELD_DEPLOY_MESSAGE`. The deployer and readers of the
targets see it whole. The 50-issue cap is applied per reader, **after** withholding (#442;
`issues.stored_error`, `_capped`): the worker stores the issues up to the 50th one that every
reader gets a line for (a `withheld` of `""` gets none), and for the rest only how many every
reader gets and the targets of the others, so a reader is listed its first 50 issues and
`…and N more issues` counts only those it would be shown: the same lines and N for an unreadable
target as for a missing one, wherever its lines fall. The stored prefix keeps every
withheld-for-someone issue before the 50th issue all readers see, so its size grows with the
project's own files (for example a glossary link listing many missing columns); every reader still
sees at most 50 issues. The deployer reads through the same cap with every target readable. Pins:
`test_a_long_error_lists_and_counts_an_unreadable_target_as_a_missing_one` (references),
`test_a_long_error_counts_an_unreadable_linked_table_as_a_missing_one` (glossary links), `test_two_references_to_one_hidden_target_read_like_two_missing_targets`,
`test_a_run_principal_refusal_reads_like_a_missing_target_in_its_place`, the artifact and clash
tests in `test_projects_deploys.py`. Residuals:

- The replacement of a SQL asset's or a Python parameter's artifact line stays among the asset's
  kind issues, after the not-found lines, where a missing input's `table 'x' not found` would sit
  among those (one per name, at its first reader); a reader who compares the order or the count
  of lines can tell the name exists. A replaced clash line leaves the deploy failed for a reason
  the reader is not shown.
- `generated_name_issues` ("A check named `ref_x` is generated for …") is raised only for a
  reference that resolved, and carries no targets; it needs the author to name a hand-written
  check like a generated one, and a successful deploy would reveal the same.
- An error stored before this release has no lines and is shown whole. In practice nothing is
  exposed by it: the reference issues come from #384/#386/#387, which no release contains
  (the last tag is v0.21.0); the artifact and clash lines are older and were shown whole before.

The rows are written only by a deploy, a rollback and a run's table creation
(`catalog/model_metadata.py`); REST, the SDK and the CLI only read them. References are held by
name, as the header names its target: a table renamed through the Iceberg REST catalog is no longer
the target of references to its old name, and a later table of that name is, as the reference's
generated check reads it. A generated reference check's `error` never names the target either
(one exception below): the pre-check texts (`runs/model_precheck.py`) name only the asset's path
and column, the count's
refused and missing cases are `ERROR_UNREADABLE`, other failures are the engine's error type or the
cause in words, and the one fixed text that names a table, the row filter or column mask failure,
is replaced by its variant that names none unless it names the checked table (`error_text(...,
checked_table=)`, which the worker passes for a reference check; `test_policy_read_errors.py`).
The exception is `AT_NEEDED` (#431): a reference without `at:` whose target another repository
has since switched to `write: history` errors naming the target and the missing `at:`. It is
written only after the run's principal is found to be allowed to read the target (the same
`permits` call that guards the column read) and only when the target's builder's current
manifest says `write: history` (not merely `valid_from`/`valid_to` columns), and the result is
withheld whole from a reader who may not read the target (`runs/hidden_checks.py`; every
reference check from a task reader). The deploy that switches the table warns with the
deployer's visibility (`DeployService._history_warnings`, a `{"warning", "tables"}` object shown
as an impact warning is). Pins: `test_a_reference_without_at_to_a_history_table_of_another_repository_fails`,
`test_switching_a_table_to_history_warns_of_references_without_at_elsewhere`.
The renamed table keeps its model rows (keyed by its id) under its new
name until it is dropped. Pins: `test_describe_table.py`
(`test_a_missing_target_and_an_unreadable_target_look_the_same_to_a_reader`,
`test_incoming_references_count_hidden_sources`, the two rename tests), `test_tables.py` in
lakana-server, `test_undrop_restores_the_model_and_its_references`.

### Layer rules (#252)

`layer_rules.layer_issues` reads only the parsed assets and `lakana.yaml`'s `layers:`. It looks
nothing up: a table's layer is the first part of its name (`layers.layer_of`), so whether an
issue appears never depends on whether a table exists or whether the deployer may read it, and
every name in a message is one the deployer wrote. Nothing is enforced at run time, in ad-hoc
SQL, through the SDK or over the Iceberg REST catalog: layer rules describe how a project is
built, not who may read what.

A failed deploy's error reaches every reader of the environment, and a read issue names what an
asset reads, which the project version view hides from a reader who may not read it. So every
read issue (a SQL table, a Python input, a `references:` target, a source) carries
`targets=(read,)` and `withheld` = ``` `<asset>` breaks layers.<layer>.reads with a read that is
not shown to you```, swapped in by position through `error_for_reader`. A long-form reference
`a.b.c` carries both readings (`a.b.c` and `a.b`), so a reader sees it only when it may read both.
Write, kind and outside-the-layers issues name only the asset, and a connection issue the asset and
its connection; the version view shows both anyway, so they carry no targets. A name in a layer
message that `unsafe_identifier` flags is escaped with `shown()` (plain non-ASCII letters show as
written, as in the not-found line): a quoted SQL identifier may hold a line feed or an escape, and
raw it would split one issue into two lines, so `error_for_reader`, which swaps a line by position,
would leave the second half of a withheld read visible
(`test_a_read_name_with_a_control_character_is_escaped_and_withheld_whole`). Pins:
`test_a_read_issue_is_withheld_from_a_reader_who_may_not_read_the_target`,
`test_a_long_form_reference_is_classified_by_its_first_part_and_withheld_by_both_readings`,
`test_layer_issues_come_after_the_reference_issues`,
`test_a_source_read_and_a_python_input_are_withheld_by_their_name`. Residuals:

- Order: an asset's read issues are sorted by name, so where a withheld line sits among the
  asset's visible read lines narrows down the hidden name (between visible `gold.sales_2024` and
  `gold.sales_2026`, it sorts between them).
- Count: each hidden offending read makes one withheld line, so a reader learns how many reads
  of the asset break the rule that it may not see.
- Missing tables: a read of a table that does not exist is already named by the deploy's
  `table 'x' not found` line at the same place, so withholding protects only tables that exist;
  a withheld line with no not-found line beside it tells the reader that the hidden table exists
  and the deployer may read it, or that this project or another repository builds it.
- The rule: the withheld line names the rule it breaks (`layers.gold.reads`), and the rules are in
  every project version's `manifest["layers"]`, which any `READ_ENVIRONMENT` reader sees. So the
  reader learns which group the hidden read is in: under the medallion default, a withheld line on
  a gold asset means a bronze table or a source.

### The glossary's deploy checks (#375)

`DeployService.validate_glossary` resolves each linked table through `_target_info`, the lookup
references use: a table the project builds, or an existing table the deployer may read
(`_readable_type`). A missing table and an unreadable one get the same text,
`missing_link_message`, and its `(did you mean …?)` hint comes from the project's own tables
only. A table the repository's current version builds that the new project no longer builds counts
as missing too. So the deployer learns nothing from a link that a reference would not tell it.

A failed deploy's error reaches every reader of the environment, so an unreadable linked table must
read exactly like a missing one there too. A missing table makes **one** line per term and table,
so a table outside the project gets the same: every column or artifact issue about it carries
`targets=(table,)` and stands at the table's own line. The first such issue per term and table is
withheld as the missing-table text with the same hint, and the later ones as `""`, so
`error_for_reader` drops them. Without this, the number of lines a reader is shown would tell it
the table exists and how many of the listed columns are wrong. Pins:
`test_wrong_columns_of_an_unreadable_table_read_exactly_like_a_missing_table` (flow and block
lists), `test_an_unreadable_table_gets_the_close_name_hint_a_missing_table_gets`,
`test_a_link_to_a_table_the_deployer_may_not_read_reads_as_missing` (real grants),
`test_a_column_of_another_repositorys_table_is_checked_and_withheld`.

Refused texts are escaped or refused before any message repeats them. Without this, a line feed,
a bidirectional control or a line separator from a glossary file would forge a line of the stored
error, and `error_for_reader`, which swaps lines by position, would show part of a withheld line.
Term ids, related ids, `translations/<lang>.yaml` `glossary:` keys and unknown fields go through
`shown_key`. A `links:` table key, or a column name, with an `unsafe_identifier` character, spaces
around it or more than 1,024 characters is refused. Names and synonyms pass `checked_label`
(one line, no tab) before the synonym rules quote them. Pins:
`test_a_refused_related_id_cannot_forge_a_line`, `test_a_refused_synonym_cannot_forge_a_line`,
`test_a_link_table_key_with_a_control_or_bidi_character_cannot_forge_a_line`,
`test_a_link_table_or_column_name_over_1024_characters_is_refused`.

A term id another repository owns is refused naming that repository (`owned_elsewhere_message`). A
term id and its repository are not secret within an environment: every `READ_ENVIRONMENT`
reader is shown a term with its repository. Residuals:

- Columns that the deploy cannot see (`SELECT *`, a Python asset) are not checked, for project
  tables as well as for others, so no message tells anything of them.

## The metadata graph (#374)

| Read | Needs | Notes |
|---|---|---|
| `GET .../graph/lineage`, `.../graph/neighbours` (`client.graph`, `lakana graph`) | per node: `READ_TABLE` (table, column, measure, check); `READ_TABLE` on source and target (reference, generated `ref_` check; the target by name when it does not exist); `MANAGE_POLICY` + `READ_TABLE` (row filter, column mask); `READ_ENVIRONMENT` + `READ_TABLE` on the output (asset); `READ_ENVIRONMENT` (job, term); `READ_ENVIRONMENT` and not a task token (connection, as `GET …/connections`); hidden ones are not added and their edges omitted | `graph_service._Visibility`, decided before a node is added, in one `permits_each` batch per request: every table of the environment, every table name a record points at, `READ_ENVIRONMENT` and `MANAGE_POLICY`. With `GrantAuthorization` that batch is four statements however large the environment (memberships, grants, the environment's id, its tables: `test_graph_real_grants.py`), so the authorization work no longer grows with the tables a walk reaches or hides. A hidden node is never added, walked through or counted: there is no `hidden` field, and the step budget (200,000) counts only edges to visible nodes, so neither an answer nor a 422 reveals one. The 10 s time budget covers all of a request's work, hidden included: the clock is read after the load, after the visibility batch, and every 256 edges examined, to a visible node or a hidden one. Time is the one channel in which hidden work can show; accepted, because it tells at most that something large exists (R8). A hidden or missing start, and a missing environment for a caller without `READ_ENVIRONMENT`, all answer one `NO_NODE` 404 text. A refusal for a wrong start kind is decided from the id's prefix alone, before any lookup. Jobs: a job needs `READ_ENVIRONMENT`, and its `runs` edge to an asset the reader may not see is cut with that asset (a job is never a way round a hidden asset). Jobs and connections in lineage (`_attach_leaves`): after the walk, each asset of the answer brings the jobs that run it and the connections it declares (`uses`, read with `projects.manifest.entry_connections`, so a bare string or an invalid name is never a node), at the asset's distance; they are leaves, so they cost no depth and the walk never goes through them (a connection two assets share is no way from one to the other), and each edge to a visible one counts against the step budget. A connection needs `READ_ENVIRONMENT` and a caller that is not a task token (`connections.service.acts_for_a_task`, the one predicate `_refuse_task` and `lineage_graph._may_see_connections` use too; `_Visibility` decides it once per request), because a task must not learn the environment's connection names. A hidden job or connection is not added and its edge is omitted, with no placeholder: a task token's answer for an asset that declares a connection equals one for an asset that declares none, and a `connection:<name>` start it may not see answers the same `NO_NODE` 404 as an undeclared name. `connection_kind` is the connection row's kind, or `null` for a declared name without a row. Pins: `test_graph_leaves.py` (`test_a_task_token_never_sees_a_connection_node`, `test_a_task_token_never_sees_a_connection_through_neighbours`, `test_a_hidden_connection_start_reads_like_an_undeclared_name`, `test_a_reader_without_read_environment_sees_no_job_or_connection`, `test_a_job_shows_only_its_edges_to_visible_assets`, `test_an_untrusted_connection_name_is_dropped`, `test_lineage_graph_and_connection_service_share_the_task_rule`). Policies: `table show` shows none, so the rule is the policy listing's (`MANAGE_POLICY` at instance scope) plus the table's `READ_TABLE`. For a reader with `MANAGE_POLICY` only, the graph reads each field-id-bound masked table's current fields from storage (`current_fields`) to link a mask to its column's current name: each table once per request (`_MaskFields`), no read started once half the time budget is spent, and each read given only what is left of that half (a thread read with a timeout; a read past it is abandoned and the stored name kept), so slow storage never turns into `GraphBusyError` from these reads alone (PR #465's review; pins: `test_mask_fields_are_read_once_per_table_and_stop_while_time_is_left`, `test_a_read_past_its_time_gives_no_fields_without_waiting_for_storage`). Deployment facts need `READ_ENVIRONMENT` as well: a node's `repository` and a table's `owner` (its building asset's owner) are `None` without it, so a reader of a table alone does not learn that a hidden asset builds it or who owns that asset (`test_assets_and_jobs_need_read_environment`, `test_repositories_need_read_environment`). Node attributes never include SQL, expressions or a policy's subject. Pins: the tests in `test_graph_walk.py` (`test_a_hidden_table_cuts_the_walk_and_leaves_no_trace`, `test_the_step_budget_refuses_and_counts_only_what_the_reader_sees`) and `test_graph.py` (server). |
| `GET .../graph/impact` (`client.graph.impact`, `lakana graph impact`) | the per-node rules of lineage and neighbours | `graph_impact.py` walks only `_Context.around`, so it is cut at every hidden node; a reason names only the start, a table the walk reached, or the other end of a visible reference or asset. `may_use` is computed only from what the reader sees. `NO_KEY` (a table without a declared key) is refused only after the start is known to be visible, so a hidden table answers `NO_NODE` whatever `key` says. `KEY_NEEDS_TABLE` (`key=true` with a column) and `IMPACT_KINDS` (a start that is neither a table nor a column) are decided from the input's syntax alone, before any lookup, so they tell nothing of the environment. The time and step budgets are lineage's. |
| `GET .../graph/join-path` (`client.graph.join_path`, `lakana graph join-path`) | `READ_TABLE` on each table of a path; a reference needs both its tables | References come from `around`, so a path never crosses a hidden table or a hidden reference. "No path" has one text (`NO_PATH`) for a pair with no path and for one whose every path is hidden; `more_paths` counts only visible paths, so neither answer nor count tells of a hidden one. A start or goal that is not a table (`JOIN_KINDS`) is refused from the input's syntax alone, before any lookup; the same table twice (`SAME_TABLE`) only after both are known to be visible. A reference whose own or target column no longer exists is never a step (a join on it would fail). |
| The deploy warning (`DeployService`, `IMPACT_WARNING`) | the deployer's `permits` when the deploy runs; at read time the deployer (not its CI or task tokens), or `READ_ENVIRONMENT` plus `READ_TABLE` on every table the warning names | Computed with the deployer's visibility, so only what the deployer may see is named. The worker computes it with the run's principal without the CI token's scope (`lakana_worker/deploy.py` builds the principal from its row), so for a CI deploy it holds what the service account may see; the deployer shortcut (`_is_deployer`) therefore applies only to the run's principal with neither `ci_scope` nor `task_scope`. A task token of the deployer (bound or not, limited to its declared assets) is likewise an other reader: it holds `READ_ENVIRONMENT` through its principal but `READ_TABLE` only within its scope, so it is shown no warning naming a table outside it (pin: `test_a_task_token_of_the_deployer_is_shown_no_impact_warning_outside_its_scope`). A CI token (which reads nothing, `CiScope`) goes through the other-reader rule, which `GrantAuthorization` refuses it, so no impact warning reaches a CI log; people see it with `lakana deploys get` (pin: `test_a_ci_token_is_shown_no_impact_warning_its_principals_grants_would_show`, a CI token whose principal holds `VIEWER`). The check names only the references, measures, checks and glossary terms on each removed table or column, and the assets that read it (#451): every reader of a removed table; for a removed column only an asset whose manifest lineage (kept only for an entry that lists its columns) traces one of its columns to it, with what names those derived columns (`impact_of(named_only=True)`, `graph_impact._readers`, the `EnvironmentGraph.column_readers` index so a column nothing traces to costs no walk of the table's readers). An asset is visible by the graph's rule (`READ_ENVIRONMENT` and `READ_TABLE` on its output) and its stored line names its output table, so a reader who may not read that table is not shown the line (pin: `test_a_table_no_longer_built_names_the_assets_of_other_repositories_that_read_it`). Nothing further downstream is walked, and only those nodes are built, so its cost inside the deploy's locks grows with the declarations and direct readers, not with what lies downstream (`test_twenty_removals_with_much_downstream_report_the_declarations_well_within_the_budget`, 2,000 and 5,500 assets). At read time each listing asks `READ_ENVIRONMENT` and every named table once, in one `permits_each` batch per run (`_WarningReads.may_read`). Every manifest name in a line is escaped (`_named`, `_typed`: control, format and surrogate characters and line separators as escapes, hint arguments shell-quoted), the `IMPACT_UNREADABLE` line's table included (`test_a_removed_item_the_graph_cannot_read_escapes_its_tables_name`). The 2 s budget is read inside `load_graph` (after its database rows and after each repository's part, `check=budget.check`) and after the visibility batch, so a step between two reads is not itself bounded: a very large environment can hold the deploy's locks past 2 s by the reading of its rows, one repository's manifest or one `permits_each` (pin: `test_the_graph_load_stops_at_the_budget_between_repositories`). A deployer without `READ_ENVIRONMENT` sees no repository of any node (repository and owner need `READ_ENVIRONMENT`), so gets no impact warning at all. Stored as `{"warning", "tables"}` in `deploy_runs.warnings_json`; `_stored_warnings` shows it to the deployer, and to another reader only with `READ_ENVIRONMENT` (it names glossary terms and repositories) and `_may_read` on every named table (F10: a `ref_` check's target table must be readable to see that line), else leaves it out with no count. The "more" and "unchecked" lines name every removed table, so they follow the same rule (F11: readers other than the deployer need `READ_ENVIRONMENT`). Covers removed tables and columns only; a retype is not seen at deploy, it is warned of at the run that makes it (#446, next row). Pins: `test_a_reader_sees_a_stored_warning_only_when_it_may_read_every_table_it_names`, `test_the_deployers_visibility_leaves_out_what_it_may_not_see`. |
| The retype warning (`catalog/retype_impact.py`, `impact_warnings` on a task, #446) | nothing when computed (it runs inside a task's write, with `_SeesTheGraph`: it permits only `READ_TABLE` and `READ_ENVIRONMENT` and its `authorize` refuses everything, so it opens no action and reaches no policy node); at read time `READ_ENVIRONMENT` plus `READ_TABLE` on the retyped table and on every table a use names | Computed at the write that replaces a column (`REPLACED`) when the writer has a run context (both write paths: `write_batches` and `_commit_schema_change`), seeing every table, because no single reader's rights fit every later reader; so each use is stored on its own in `task_runs.schema_change_json["impact"]` with the tables it names (`_named_tables` plus `Hit.via`, the table an asset builds when the use names a column that asset takes from the retyped one, so a term on such a column, which `_named_tables` gives no table, is withheld from a reader who may not read the asset's table: `test_the_warning_is_withheld_from_a_reader_who_may_not_see_what_it_names[no_read_of_the_fact]`). `RunService._impacts_for_reader` asks `READ_ENVIRONMENT` and every named table in one `permits_each` batch per run view and `impact_for_reader` drops each use the reader may not see, with no count, and a column whose uses are all dropped gets no warning; the text is built per reader from what is left, so neither text nor count tells of a hidden use (the #442 rule, applied per use). The run's own repository is left out. The task's `schema_note` stays everyone's. The computation runs in a savepoint with a 2 s budget, read as the deploy warning's is (inside `load_graph` after its rows and after each repository's part, after the visibility batch, after each column's walk and after the build), so the write can run past 2 s by one such step (reading the rows, one repository's manifest, one `permits_each`), and catches every exception: the write never fails for it, and an `unchecked` entry per column says so (`test_a_run_whose_impact_cannot_be_computed_still_writes_and_says_so`); it is not computed outside a run (`test_a_write_outside_a_run_computes_no_impact`). A set-back that clears `schema_change_json` clears it too. Names in the text go through `warning_text.named`/`typed`, as the deploy warning's do. Pins: `test_retype_impact.py`, the server's `test_a_retyped_column_shows_its_uses_to_a_reader_who_may_read_what_they_name`; both write paths pinned by `test_a_retyping_run_names_what_other_repositories_use_the_column_for[write|iceberg_commit]`. |

## The tools for AI agents (M8b)

| Read | Needs | Notes |
|---|---|---|
| The tools of `lakana mcp serve` (`lakana.mcp`) | what each REST route they call needs of the person who started the command | A client like the CLI, on the person's machine with the person's token: it adds no right and checks none, and the server refuses and audits as for any other client. Without `--allow` no tool writes to a table or to metadata; the tools it offers are in the next row. `run_query` takes no target and submits an ordinary query, so the worker's guard refuses any statement but a read and the tool passes on the cause (`invalid_query`). It and `preview_table` are marked as read-only: they modify nothing but the history of queries and the audit log. `run_query` and `preview_table` run as the person, with their row filters and column masks, and are audited as their queries; when the agent cancels the call or leaves, or SIGINT or SIGTERM ends the process, the query is cancelled. `get_query_result` and `cancel_query` reach only the person's own queries: the API decides for the first, and the second reads the status first, which only the submitter may, since the cancel route also serves administrators. `cancel_query` refuses (`not_a_read`) a query with a write mode or a maintenance request and one of a task; it may stop a read the person started elsewhere, and its description tells the agent to ask first. Check results the person may not see are counted in `note` and `tasks.hidden_checks`, so that an agent does not report that all checks passed (pins: `test_no_query_reads_a_file_or_an_address`, `test_check_results_a_reader_may_not_see_are_counted`, `test_cancel_query_refuses_a_query_that_does_more_than_read`, `test_no_statement_that_writes_gets_through`, `test_a_restricted_reader_s_agent_sees_what_the_reader_sees`, `test_cancel_query_stops_only_a_query_of_the_person`). With `--metadata-only` the tools marked `data` in the registry (rows and task logs) are neither listed nor callable, and the error texts of tasks and checks named in `quoting`, which may quote a value, are `null`. The option limits what these tools return, not what an agent with a shell and the same sign-in can do, and names, descriptions, SQL, definitions and deploy messages still reach the model. What a tool returns is untrusted: names, labels, descriptions, terms, SQL, file texts, rows, errors and logs were written by others, so they stand only in fields of the structured answer, never in a tool's name or description, and the server's fixed instructions say that they are data. That lowers the risk that an agent follows them and does not remove it. An error carries `code`, `detail` and `status`: the API's own `detail`, with the token and a user name and password of the address taken out in plain, percent-encoded and Basic form (`_masked`); a fixed sentence for an answer without a code of Lakana, such as a proxy's page; never a traceback or the text of an unforeseen exception. An answer carries only the fields the registry names for its tool, so where data lies (`storage_root`) and the names of secrets are not in it |
| The tools behind `--allow` (`lakana.mcp._changes`) | `DEPLOY` for `dry_run_deploy`, `deploy` and `rollback`, `RUN` for `start_run`, `cancel_run` and `resume_run`, and `READ_ENVIRONMENT` for all: the API decides, and its refusal arrives unchanged | The options only take tools away from what the sign-in may do; they add no right and are no barrier to an agent with a shell and the same sign-in. A tool is offered only when a value of `--allow` names it (`Tool.allow`); otherwise it is neither listed nor callable, and no request leaves. **Protection:** every one of them, the dry run too, reads the environment in the same call (`_environment`), again after the person agreed, and refuses a protected one that `--allow-protected` does not name (`environment_protected`), an answer that names another environment or no protection, and an environment it cannot read; nothing is cached. Between that read and the change the protection can still change on the server, which then applies its own rules. **Consent:** when the client declares form elicitation, each tool but the dry run asks the person (`_consent.py`): for the 2025 protocol by a request with a limit of 5 minutes, which holds no place of another call; from 2026-07-28 on by a question that answers the call. The later answer counts once, for the same tool and arguments and within 5 minutes, by a random state that only this process knows; an unknown, used or expired one is `question_closed`, which says that an earlier call may have changed something. Only `accept` is a yes; an error, a timeout or anything else is `not_confirmed`. **The yes is for what was shown:** each tool builds its question again right before it sends (`_as_agreed`); when that differs, the environment's protection included, the person is asked once more (`MOST_TIMES`), then the call ends with `changed_meanwhile`. **Protected environments always need a yes:** `_as_agreed`, the last look before the request, with the protection read in the same call, is the one place that decides. In a protected environment it lets a change through only when a person agreed to just this question, with and without `--unattended`; otherwise they are asked, and a client that cannot ask (no elicitation, or only by URL) is refused (`confirmation_needed`), `--allow-protected` or not. It knows no option, so do not pass it one. Outside protected environments `--allow` is the consent of a client that cannot ask, and **`--unattended`** (only with `--allow`) asks nobody, since programs without a person declare elicitation and cancel every question. `dry_run_deploy` changes nothing and never asks. `Question.protected` has no default, so a new tool must say it (pins: `test_a_change_in_a_protected_environment_always_needs_a_yes`, `test_a_protection_that_appears_is_seen_by_the_next_call`, `test_a_protected_environment_needs_the_yes_of_whoever_changes_it`, `test_unattended_nobody_is_asked`). **The question shows everything that is sent**, whole: a new argument of a tool must stand in it, and so must a default that widens the change ("Every table of the project"). What does not fit (20 values of a kind, 200 characters each as shown) is refused unasked (`question_too_long`), never cut. The client relays the answer, so a dishonest client can lie: it is trusted as the program that holds the sign-in. The question is fixed text; a value stands on its own line in quotes, with every character outside `A-Za-z0-9_.*?![]-`, the backslash too, written as `\u` and four digits or `\U` and eight, so two values never look the same (`_quoted`). **What can be deployed:** a full commit id (40 digits) of a repository by its registered name; the worker refuses a commit that no branch or tag of it contains, so a pull request from a fork cannot be named. **Repeats:** a change is sent once and never retried. The same deploy or rollback, or the same job, under way is refused (`already_running`); the API refuses a second run of a project. An answer that is lost, unreadable or a 5xx is `outcome_unknown` (`_is_refusal`), never a failure; the answer of a call the agent gave up on goes to the next call like it, once, within 10 minutes (`Attempts`), which is looked at before the person's answer, so a repeated confirmed call never hears that nothing was changed. **Left out for good:** grants, policies, secrets, tokens, principals, dropping, maintenance, break-glass and `into`; do not add a parameter that overrides a refusal. Pins: `test_a_tool_that_is_not_allowed_is_refused_by_name`, `test_a_protected_environment_is_refused_unless_it_is_named`, `test_an_environment_that_becomes_protected_meanwhile_is_refused`, `test_a_protection_that_cannot_be_read_is_a_refusal`, `test_without_a_yes_nothing_happens`, `test_an_answer_counts_once_and_only_for_the_call_it_was_asked_for`, `test_a_value_cannot_imitate_the_question`, `test_everything_a_run_would_build_stands_in_the_question`, `test_what_cannot_be_shown_whole_is_refused_unasked`, `test_a_yes_counts_only_for_what_was_shown`, `test_a_confirmed_call_that_is_repeated_gets_the_first_ones_answer`, `test_a_change_whose_answer_is_lost_is_called_unknown_not_failed`, `test_the_options_add_no_right_to_a_reader`, `test_what_an_agent_does_stands_under_its_own_token` |
| `lakana mcp serve --http` (`lakana.mcp._http`, `_caller.py`) | a token of Lakana in each request; then as the rows above, for that token | **No credential of its own:** the command takes the address from `--url` or `LAKANA_URL`, never opens the profile file, refuses `--profile` and an address with a password, and does not use `LAKANA_TOKEN`. Do not add a fallback. **Order of the checks** (`Front._answer`, cheapest first): `/healthz`, `Host` and `Origin` (the library's middleware, with this machine's names and `--public-url`), path, header size, exactly one `Authorization: Bearer lakana_<kind>_...`, method; then Lakana is asked by `whoami` whose token it is, for every request and without a cache, so revoking works at once (`_checks.py` decides whose turn it is: tokens accepted in the last 15 minutes, known by their HMAC, have 8 places of their own, others 8 and a queue of 32 (16 of one token), one identity or unknown token 3 at a time; a waiting check whose client has gone is dropped, and none waits longer than 10 s; only a refusal, 401 or 403, makes a token unknown, never a Lakana that is busy or away (pin: `test_who_is_known_stays_so_while_lakana_falters`); do not use that memory for anything but the queue and the place of a connection, never for an answer); then the limits of the identity, and only then the body is read. **Bound to the token:** consent, attempts and the owner of a session are kept under an HMAC of the token with a key of the process (the library compares the session's owner, which is that mark). The tools read the caller from the request at hand (`_caller_of`), never from the session. Limits are counted for the identity over all its tokens. New state that outlives a request belongs in `_Token` or `_Person`, never in the module, the server or the session. **What goes out:** one `httpx` client per purpose, which accepts no cookie, follows no redirect, and uses a proxy of the environment only for an `https://` address; the token is set per call; the header is removed before the library sees the request; no answer to a refused request names Lakana's address, a version or a principal. **Limits:** constants at the top of `_http.py` and `_caller.py`; one identity can take neither all requests, nor all places, nor all token checks. A connection too many (`_make_room`) cuts, of those without an accepted token, the one that was opened first, busy or idle: not the one that was quiet for longest, since a stranger renews that by reading a little. Only when there is none it cuts the accepted idle one that was quiet for longest, never an accepted busy one (`_busy`: a request is being answered, or a part of an answer is still to be sent); if all are such, the new one is closed. `Front._answer` tells the connection by `scope[_ACCEPTED]` whether its token is a good one: at once when the queue of the checks knows it (`known_as`), otherwise after `whoami`. A 401 or 403 takes that back, whatever came through the connection before; a Lakana that is busy or away changes nothing. That decides on the place only: `whoami` is asked for every request all the same (pins: `test_a_token_that_is_known_keeps_its_place_while_lakana_is_slow`, `test_a_refused_token_protects_its_connection_no_longer`, `test_strangers_make_room_before_anybody_whose_token_was_accepted`, `test_strangers_cannot_keep_a_connection_from_others`, `test_an_answer_that_was_read_slowly_ends_when_it_was_read`), and `_few_lines` writes what a stranger can log once a minute. **The end of a call:** a broken connection cancels it and its query (`Presence`), also in the 2025 protocol, where the library would go on; `_Connection` closes a client that sends its head too slowly or does not read its answer. It builds on inner parts of uvicorn's `H11Protocol`, which `lacking_in_uvicorn` names and the command looks for before it listens (a new one that you use belongs there), so the extra `mcp` names uvicorn and starlette itself, and `test_a_client_that_sends_too_slowly_is_cut_off` and `test_a_client_that_does_not_read_is_cut_off` must pass before their range is widened. `--allow`, `--allow-protected`, `--unattended` and `--metadata-only` hold for everybody in the process, and the names of `--allow-protected` are not checked at the start, since there is nobody to ask as; a misspelt one opens nothing. Threats and residuals: `docs/security/threat-model.md`, "AI agents (M8b)". Pins: `test_each_request_is_answered_as_the_token_it_brings`, `test_a_session_is_of_no_use_with_another_token`, `test_a_revoked_token_ends_with_the_next_request`, `test_without_one_usable_token_nobody_is_asked`, `test_names_that_were_not_given_are_refused`, `test_a_question_can_only_be_answered_by_whom_it_was_put_to`, `test_a_question_in_a_session_can_only_be_answered_with_its_token`, `test_the_same_call_of_another_is_a_call_of_its_own`, `test_one_identity_cannot_take_every_place`, `test_the_query_of_a_client_that_vanishes_is_cancelled`, `test_nothing_of_one_answer_goes_with_the_request_of_another`, `test_a_redirect_takes_the_token_nowhere`, `test_two_tokens_on_one_process_see_only_their_own_rights`, `test_nobody_can_hold_up_the_checks_of_others`, `test_strangers_cannot_keep_a_connection_from_others`, `test_a_proxy_of_the_environment_reads_no_token`, `test_a_stranger_cannot_fill_the_log` |

## Table health: who sees the readers and the signals

| Action | Needs | Notes |
|---|---|---|
| `GET .../tables/{name}/health` | `READ_TABLE` on the table | Checked first, so a missing right is `403` before anything is read. |
| `GET .../tables/{name}/health/signals`, and `signals` in the health answer | `READ_TABLE` on the table | Checked first (`403` before anything is read). The values are decided by `Visibility` below. |
| The `readers` of that answer | `MANAGE_GRANT` and the `ADMIN` role at instance scope (`grants.admin.may_see_grants`) | The grants listing's rule asked as a yes or no: nothing is recorded as `AUTHORIZATION_DENIED` for a `False`, and the field is `null`, not an error. The helper lives in `grants/admin.py` because `test_admin_only_call_sites.py` allows the three actions nowhere else. `readers=false` returns no names and writes no `ACTIVITY_VIEWED`. The table page sends it from Overview, which does not need the names, and from the Health tab of everyone who is not an instance administrator (`whoami.admin`); an administrator's Health tab asks with the names and, when that read is refused with 503 because it could not be audited, reads again with `readers=false`, so it shows the count and no names. |
| `last_read_at` and `readers_7d` (the table answer, and the catalog list) | `READ_TABLE` on the table | The deliberate loosening of the `readers` rule by a time and a count: anyone who may read a table sees when a succeeded query last read it and how many principals read it in the last 7 UTC days, never a name. Names stay with the row above. Seeing the time and the count writes no `ACTIVITY_VIEWED`; `readers` stays audited. Pins: `test_reader_names_stay_with_administrators`, `test_the_last_read_and_its_count_are_not_audited_as_activity_viewed`, `test_readers_7d_counts_principals_never_names_and_equals_the_readers_window`. |

Signal values reveal data, so `catalog/health_read.py` (`Visibility`, `visibility_for`) decides per reader, and fails closed. A masked column with a mask that applies to the reader (no unmasked access): name, state, time and snapshot id stay, `observed`, `band` and `alert` are `None` and `values_hidden` is true. A mask bound to field ids (#120) is hidden by its field id, under every name that field has had in the table's schemas (`_every_name`); a health row carries only a name, so a name the field once had stays hidden after another column takes it, and other columns' values are shown. When any mask applies to the reader, values under a name the current schema no longer has are hidden too (`Visibility.columns`), and a table whose metadata cannot be read, or that has none, hides all values for such a reader. A bound mask whose field the current schema no longer has, a mask on an Iceberg table that is not bound to a field, and a bound row the resolver cannot read (`UnreadablePolicyError`, e.g. no `column_field_id`) hide all values (the query path refuses such reads). A row filter that applies to the reader hides every value-revealing number (bounds, null rates, bands, alert values) for all columns; volume, freshness and schema stay (freshness is the time since the last snapshot, which `last_write_at` of the health and of `table show` shows the same reader). In a message, `payload._values_withheld` still withholds a freshness alert's times under any row filter, like every other signal's values (the value-free text names what writes the table). A kept table shows aggregates and snapshot ids, never rows, current metadata or file locations (`_NOTHING_OF_A_KEPT_TABLE` in `test_catalog_kept.py`). Pins: `test_health_read.py`, `test_tables_health.py`.

**A blocking health signal (#340).** `health: {signal: block}` adds a generated `health_<signal>` check (`projects/health_checks.py`) that the worker judges from the recorded rows (`task_checks._health_result`). Its `error` (`runs/checks.HEALTH_BLOCKED`) names the signal, the column, the snapshot and the next step, never a value or band: it reaches the task's `error_message` and the free-text log, which every reader of the run reads (`authorize_run_read`: `RUN` or `READ_ENVIRONMENT`, no table right and no policy), so it points to `lakana table health … --signals`, where `Visibility` applies. `lakana check rows` of it is a `CheckSqlGoneError` with its own text, before any query is queued. A set-back marks the rows of the snapshots it takes out (`set_back_at`, `forget_set_back`) instead of deleting them, so the reason for the block stays in the history under the same `Visibility`; `NOT_SET_BACK` keeps them out of the current state, the last firings and the band. A first build left not published has its rows deleted: its data is refused to every reader, so no number of it is kept. Its check text (`HEALTH_BLOCKED_FIRST_BUILD`) then names no command, since there is nothing to show. The check judges every snapshot of the task run's own chain (`health_record.own_chain`, the walk `forget_set_back` uses), not only the tip. Pins: `test_a_fired_block_signal_fails_the_task_and_sets_the_table_back` (the check's `error` holds no value), `test_task_checks_health.py`, `test_runs_checks.py`, `test_catalog_rollback.py`, `test_health_read.py`.

**Health messages (#340).** A fired signal is queued for the `notify:` of every job whose selection holds the table (`catalog/health_jobs.py`, `queue_health_notifications`), event `health`, in the commit's transaction: everything is read before `commit_metadata_pointer` (deployed manifests, the run's own checks, the previous observation, the queued pairs) and only added after it, so the `tables` row lock is held for no read. A non-database error there is logged and queues nothing, never failing the write; a database error fails the commit like the signal rows. The previous observation is read with `NOT_SET_BACK`, so a set-back firing never silences the next one; a delivery for a signal marked set back later is still sent (the FK, `ON DELETE CASCADE`, keeps it; a first build's deleted rows take their deliveries with them). A webhook's readers are outside Lakana's authorization: no policy can be asked about them, so `payload._values_withheld` decides by the table alone. Any row filter that is not revoked hides the values of every signal; any column mask that is not revoked hides those of every `null_rate` and `range` signal (all columns, since a mask written before a rename may name the column differently). Then the alert is `health_signals.value_free_alert`: table, signal, column, snapshot, time and next step, like `HEALTH_BLOCKED`, and never the reason, so the channel does not learn that a policy exists. Damaged stored values give the same text. Otherwise the alert carries the band and the value (spec §7, Q3: the targets belong to the repository that builds the table). A health message carries values and goes only to the `notify:` targets of the jobs that build the table, the repository's own webhooks, as decided in Q3; it is never sent to a target of another repository. Its run-context wiring is pinned by `test_a_judged_block_signal_of_a_task_run_is_not_also_sent`. Pins: `test_health_notifications.py`, `test_notifications_payload.py`, `test_notify.py`.

Seeing `readers` that name anyone other than the caller writes `ACTIVITY_VIEWED` (`view: table_readers`, the table as scope, `filters: {days}`), once per caller, token and table per `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`, before the answer is built; if that row cannot be written the request is a 503 and returns nothing (see the query-list bullet on the view audit). `readers` that are `null`, empty or only the caller write nothing.

`table_reads` holds who read what, by day; it is written only by the worker, in the transaction that completes a succeeded query (`catalog/health.py`, `record_table_reads`), and deleted by the housekeeping sweep after `LAKANA_TABLE_READS__KEEP_DAYS`. A Python task reads its inputs through the query API (`lakana.runner._read_input`), so its reads count under the run's principal. Pins: `test_pipeline_table_reads.py`, `test_table_health.py`, `test_tables_health.py`.

## Drift (M8)

Table drift (#341, PR B) reads table data outside any query a person or a task asked for, and
stores what it read as numbers. Who sees them is decided where they are read.

**A platform read with no principal.** A commit of a table whose deployed asset declares `drift:`
adds a due `drift_profiles` row in its own transaction (`drift/queue.py`, `mark_table_due`); the
config comes only from `tables.drift_config`, which a deploy writes from the manifest entry of the
asset that builds a managed table (`catalog/descriptions.py`), never from a request. The worker
(`lakana_worker/drift_phase.py`) reads the files the snapshot added, listed from its manifests
(`field_ids.added_data_files`), in a query child with the worker's query limits and DuckDB in
allow-list mode for the table's own location (`read_url_prefix`). It refuses a table whose
location is not id-suffixed under the environment's root and a data file outside the location or
inside another table's nested location, as the query path does (`test_a_table_outside_its_location_is_not_read`).
The read is not a query run, is not audited as a read and does not count in `table_reads`, as a
check's count is not. Every identifier of the profile SQL is quoted (`profiles.profile_sql`) and
the file list is a bound variable (`rewrite_query`), so no stored name or value reaches the SQL
text. The read applies no row filter or column mask: the profile is the table's, like the
commit-time column metrics.

**Values under policies.** A `drift` signal row's `observed` and `band` hold percentiles, a median
and a most common value, so `drift` is in `health_signals.VALUE_SIGNALS`: `Visibility.hides` hides
its values under a mask on its column and under any row filter, exactly as for `null_rate` and
`range`, and the alert is left out with them (`test_drift_rows_are_hidden_under_a_mask_and_a_row_filter`).
A message about it (`payload._values_withheld`) names no value for a table with any column mask or
row filter (`drift.alerts.value_free_drift_alert`; `test_a_drift_message_of_a_masked_table_is_value_free`).
The stored profiles are read through `GET …/tables/{name}/profiles[/{snapshot_id}]`
(`drift/read.py`), under `READ_TABLE` checked before the table or the profile is looked up, so a
missing and an existing profile get the same 403 (`test_a_reader_without_read_table_is_refused_alike`).
Each column goes through the same `Visibility.hides("drift", column)`: a hidden column keeps its
name, kind and row count, and `nulls` and every value field are `None` (`values_hidden`). A row
filter, and a policy that cannot be read, hide every column
(`test_a_row_filter_hides_every_value_of_the_profile`, `test_an_unreadable_policy_hides_every_profile_value`,
`test_a_masked_column_profile_shows_counts_only`). A stored profile that does not parse shows no
rows and no columns, never a partial read.

**Never fails a write.** The marker is added in the commit, the profile after the task's outcome is
recorded and outside its lease (`tasks._run_claimed` → `profile_own_markers`), and every error is
caught and logged (`test_a_failing_profile_never_fails_the_task`). A failed attempt keeps its
claim, so the sweep (`drift_sweep.sweep_drift`, 50 markers and 300 s per sweep) takes it after
`CLAIM_SECONDS`; after 3 attempts the marker is `failed` with one table-level `no_metrics` row.
`every:` (at least 1 h) bounds the scans a fast writer causes to one per hour per table.

**Retention.** `health_sweep._delete_old_profiles` deletes table profiles past
`LAKANA_HEALTH__RETENTION_DAYS`, but each table's newest done profile and every `reference` row; a
deploy that changes or drops `reference:` clears the flags (`forget_references`), and so does
removing the asset or undeploying its repository (`model_metadata.clear_health_effects`).

**Model drift (PR D).** A model's profiles are read as the run's principal, never as the
platform: `lakana_worker/model_drift_phase.py` rewrites the worker's own SQL (the training set's
or scoring set's `point_in_time_sql`, or a quoted ``SELECT *`` of the prediction table) through
`pipeline.prepare_pinned_read`, which expands views and authorizes, resolves and applies the row
filters and column masks of every base table as for any query of that principal, at the snapshots
the attempt's own reads recorded (`QueryRun.read_snapshots` of the task token's claim whose
`sql_text` equals that SQL) or the prediction write made; a table the pins do not name, or a
snapshot no longer the current one or its ancestor, is refused (`_pinned_snapshot`;
`test_a_pinned_read_reads_only_a_recorded_snapshot_still_in_the_history`). A principal that is
gone or deactivated reads nothing. The read is not a query run and is not audited as one. An
external table has no snapshots, so it is read as it is when the profile runs. Task code supplies
no profile and no SQL: a training marker's SQL is `queue.training_reads`, built in the version's
commit from the record's training sets, which `commit_model` has checked against the deployed
ones and their read columns; scoring and prediction markers are built by the worker from its
prepared attempt (`python_tasks._model_marks`). A model record with a `profile` key is refused
as an unknown field (`test_task_code_cannot_supply_a_profile`). The
scoring time of a prediction read is a bound variable (`getvariable`), and every name is quoted.

**Values a policy restricts (D11).** Per table, failing closed, judged on the base tables read:
`restricted_json`, `QueryRun.restricted_tables` and `PinnedRead.restricted` name base tables, so
each feature's declared source (feature table or spine, possibly a view) is resolved at profile
time to itself and every table behind it with `identity.task_tokens.tables_behind`, the reach a
task token's reads are bound by (`queue.tables_behind_each`). A feature counts only when one of
those tables was restricted for the training reads, the task's scoring read or the profile read,
when its reach was cut at `MAX_TABLES_BEHIND`, or when `training_json` is unreadable
(`queue.features_of`), so no value of it is stored. Real masks and row filters, on the table and
behind a view, are pinned by
`test_a_policy_on_the_table_or_behind_a_view_counts_its_features_only`; a prediction table restricted for the
principal is counted only, whole. A `drift` message (`payload.facts_for_drift`) names no value and
no segment when the version's `restricted_json` is not empty, when the column was profiled counts
only, and when the profile is gone or unreadable (`drift.notify.values_withheld`;
`test_a_restricted_versions_message_is_value_free`); the value-free messages of one column's
segments collapse into one. It goes only to the `notify:` of the jobs that build the scoring
asset, like `health`. Results and training profiles are read (PR E) through `GET …/models/{name}/drift` and
`GET …/models/{name}/versions/{version}/profile` (`MlModelService.list_drift` and
`training_profile`, `drift/read.py`), under `READ_TABLE` on the model checked before the model is
looked up (`_model_row`), so a missing and an existing model get the same 403. Every stored value
is shown to every reader of the model: a value a policy restricted was never stored (D11), so the
read applies no visibility of its own and a profile column's `values_hidden` is always `false`.
What a result names is filtered as a version's record is (`MlModelService._readable`): the scoring
asset's `table` and each table of `snapshots` only when the reader may read that table
(`test_tables_the_reader_may_not_read_are_not_named`). A task token gets no `run_id` and no
`alert` (it names the run), in a result and in `ModelVersionOut.drift`
(`test_a_task_token_sees_no_run_ids` in `test_model_drift.py`), and its `run_id` filter is
refused with 403 (`TASK_RUN_FILTER`), since whether a page came back would tell it which runs
scored the model. Accepted: only the name of a table is hidden, so a `prediction` result's
`observed`, `band` and `segment` still summarise the rows of a scoring table the reader may not
read (recorded in `docs/security/threat-model.md`). The alert is rebuilt from the stored values
with `drift.alerts.model_result_alert`, the builder the drift message uses too, and a result
whose values do not parse gets the value-free text, never a partial one. The period of `days`
starts by the database clock (`MlModelService.drift_since`), like `observed_at`.

**Never fails a run, never lost.** Training markers are added in the version's commit
(`MlModelService._add_record`), so a stop, a lost lease or a crash after it loses none.
`ModelMarks` runs inside `record_attempt`'s transaction (`tasks._finish`), in a savepoint that
rolls back and logs any error (`test_queueing_a_models_profiles_never_raises`): the scoring and
prediction markers commit with the success or not at all
(`test_a_worker_that_dies_after_the_outcome_leaves_the_marks_to_the_sweep`); an attempt whose
outcome is dropped is retried and queues them then. The memory stop records attempts itself and
queues no marks, and needs none: marks come only from Python tasks, which have no write run, so
`record_attempt`'s `on_committed` never turns their stopped attempt into a success; it is a
failure and the retry queues them (`test_a_stopping_worker_queues_no_marks_and_its_retry_does`). The profiles follow the table markers'
attempts, claims and sweep. Results are filed per scoring asset (`table_id`) and scoring set, and
a prediction column is compared only with the same asset's runs. Retention:
`health_sweep._delete_old_model_drift` deletes results and scoring and prediction profiles past
`LAKANA_HEALTH__RETENTION_DAYS`, keeping each version's first and newest prediction profile per
prediction table and segment; training profiles go with their version (FK cascade).

## Search: what a result may reveal

`GET .../environments/{env}/search` (`catalog/search.py`, `CatalogSearch`) ranks candidates in one SQL
union and applies the listings' rights to each row afterwards, in chunks, so nothing it returns, and
no text inside it, is read out for a caller who may not read it.

| Result | Needs | Notes |
|---|---|---|
| table, column | `READ_TABLE` on the table | `authz.permits` per table (cached per search), as `CatalogService.can_read_table` asks it. A column's name, type, label and description, a column's measure label and description (`table_measures`), a table's label, description, declared grain (`model_grain`) and kind (`model_kind`), and every translated text (`text_translations`) are in the row only after this check; a snippet is cut from the shown label, description, grain or measure text of a permitted row. The translation arms (`_table_translations`, `_column_translations`) emit rows of the table and column kinds, with the table's namespace and name, so `_may_see` asks the same `READ_TABLE` before their text is read; they match only the reader's languages (`lookup_chain` of `reader_languages`), never a row in the table's own main language (`coalesce(text_language, LAKANA_MAIN_LANGUAGE)`, a leftover `TextChooser` ignores too), the main-language texts always. At the same rank the rows of one hit are ordered by an integer (`sort_source`: 0 for the main arms, then the place of the language in the reader's chain), never by the spelling of a tag. A table or column found by several texts is one hit: `_permitted` skips a repeat of the same (kind, namespace, table, table type or column) **before** `_may_see`, so a repeat of a hidden table is skipped like the table and reveals nothing; a repeat still counts toward `MAX_SCANNED`. A label or translation of a column of a table the caller may not read matches nothing, not even as a table hit. A column mask hides values, not a column's name or texts, so a masked column is found by its label as by its name. A grain or kind of a table the caller may not read matches nothing for them. Search does not match reference targets; if it ever does, a hit may name only a target the caller may read. |
| run | `READ_ENVIRONMENT` | Decided once, before the runs are looked for. |
| term | `READ_ENVIRONMENT` | Decided once; without it the term arms are not built, so no term and no `matched: term` row is read. A term's key, name, synonyms and definition are visible to every reader of the environment (the term routes' rule). |
| table, column with `matched: term` | `READ_TABLE` on the table **and** `READ_ENVIRONMENT` | These rows are of the table and column kinds, so `_may_see` asks `READ_TABLE` before their text is read; their arms need `READ_ENVIRONMENT` because they carry the term's key. They match only the term's name and synonyms, in the languages the term shows. An own-text match wins over a term match at one rank (`by_term`), so a table found both ways is one hit. Pin: `test_a_term_finds_its_column_once_and_only_for_a_reader_of_the_table`; `test_without_read_environment_there_are_no_terms_and_no_term_matches`. |
| principal | `MANAGE_PRINCIPAL` at instance scope | The principal listing's rule as a yes or no; no results, not an error. |
| counts per kind | as the hits of each kind | `GET .../environments/{env}/search/kinds` (`CatalogSearch.kinds`) walks the same arms and the same `_may_see` as `search` once and counts each permitted candidate under its kind, up to `COUNT_CAP` (100; `capped` says a further permitted hit followed, or the walk was cut at `MAX_SCANNED` after the kind had already reached 100 permitted hits; at a cut any other kind keeps the count found, never `capped`, because the scan counts hidden candidates too and a flag from them would tell a reader of one table that thousands of unreadable ones match: pin `test_a_cut_walk_does_not_reveal_hidden_candidates`); only permitted candidates are counted, so a count reveals nothing a `kind`-filtered page would not. `searched` states the caller's own rights (`READ_ENVIRONMENT` for runs and terms, `MANAGE_PRINCIPAL` for principals; tables and columns always) and tells them nothing about others. For an environment that does not exist, a caller who may not read environments gets the very answer an existing environment gives them where they hold no grant (`searched` from rights alone, `_searchable`, no 404), and so does `search`. People are instance-wide, so the people arm runs for a caller with `MANAGE_PRINCIPAL` whether or not the environment exists (every environment-scoped arm is absent for a missing one): a missing environment and one where they hold no grant give identical `search` (kind people or none) and `kinds` answers. Pins: `test_an_unknown_environment_is_404_or_reads_as_one_the_caller_has_no_grant_in`, `test_a_person_search_answers_alike_for_a_missing_and_an_existing_environment`. An unreadable table or its columns never raise a count, and a kind's first hits are the first of that kind's page (pins: `test_a_count_counts_only_readable_hits`, `test_a_reader_without_the_environment_is_not_searched_for_runs_and_terms`, `test_search_kinds_counts_only_what_the_caller_may_read`). |

An environment that does not exist is `404` only for a caller who passes `READ_ENVIRONMENT`; others get an
empty page, the same as for one that exists. `MAX_SCANNED` (5,000) bounds the candidates examined per
search so a caller with few rights cannot make one search read an environment. `table_columns` holds
names and types only, in the same transaction as the schema change; a column mask hides values, not
names, as `table show` does. Pins: `test_catalog_search.py`, `test_search.py`.

## The catalog list (M7 part 3a)

`GET /api/v1/tables` and `GET /api/v1/tables/tree` (`catalog/table_listing.py`, `TableListing`) list the tables a caller may read across environments. The routes carry no `authorize` call: they pass the caller to the service, which asks every right with `permits` or `permits_each`, so reading a list is no attempt and writes no `AUTHORIZATION_DENIED` and no audit event (pins: `test_listing_writes_no_audit_event`, `test_the_last_read_and_its_count_are_not_audited_as_activity_viewed`). The service is built per request with that request's authorization (`get_table_listing`, as `get_catalog_search`), so a grant added between two requests is seen by the second (pin: `test_a_grant_added_between_two_requests_is_seen_by_the_second`). A NUL character in `environment`, `namespace`, `q` or `name` is a `422` naming the parameter, before any query (pin: `test_a_bad_parameter_is_422_naming_the_next_step`). `name` (#784, the web interface's table pickers) narrows the same rows before the rights are asked: it matches a table's own name alone, so it enumerates nothing a reader could not list without it (pins: `test_name_never_hints_at_a_table_the_caller_may_not_read`, `test_name_gives_no_hint_of_a_table_the_caller_may_not_read`).

| Part | Needs | Notes |
|---|---|---|
| a row of the list | `READ_TABLE` on the table | `permits_each`, one batch per request; an unreadable table is left out, with no "N hidden" count and no event (pins: `test_a_reader_sees_only_what_they_may_read_across_environments`, `test_q_never_finds_a_table_by_the_text_of_one_the_caller_may_not_read`). A task token lists only its declared assets (`test_a_task_token_lists_only_its_declared_assets`). |
| `q` | `READ_TABLE` on the table | The search arms of `catalog/search.py` through the walk shared with `CatalogSearch.search`; a text is read only for a readable table, and `capped` counts readable matches only (pins: `test_capped_counts_only_readable_matches`, `test_q_matches_a_column_description_and_carries_the_matching_part`). The arms keep only the readable ids in their SQL (written as literals, so no bound-parameter limit), so an unreadable row is never sorted or streamed, and the walk stops after `MAX_SCANNED` (5,000) readable candidates with `capped` set: one request costs at most one sort of the caller's own matches and 5,000 rows read (pins: `test_a_search_stops_after_max_scanned_candidates_and_says_so`, `test_unreadable_candidates_never_use_up_the_scan`). |
| `owner` | `READ_TABLE` on the table | A principal's name and kind to anyone who may read the table (the maintainer's decision: whom to contact); `null` when the owner was deleted. The second loosening, beside the readers' time and count above. Pin: `test_the_owner_is_shown_to_anyone_who_may_read_the_table`. |
| `health_summary` | `READ_TABLE` on the table | The stored word, merged per reader: a generated reference check whose target the reader may not read is left out of the word (pin: `test_a_hidden_reference_check_is_not_in_a_readers_word`). No signal value, band or message is in it. |
| `defined_by` | `READ_TABLE` on the table | `{repository, path}` of the deployed file that owns the row (`owned_by_git`, with the legacy-dotted guard `definition_for`), never the file's text: the "Defined in" location, shown to every reader of the row (ruling 2: a refusal names the file only to a `READ_TABLE` holder, and a row reaches only those). The definitions are read once per environment on the page (pins: `test_list_rows_carry_defined_by_and_actions`, `test_a_legacy_dotted_namespace_is_not_defined_by_its_lookalike`, `test_the_definitions_are_read_once_per_environment_of_the_page`). |
| `actions` | `READ_TABLE` on the table | The words of `catalog/row_actions.py` the reader's rights allow, asked in one `permits_each` batch per list, no audit event. Rights only: the server decides each request again, and git ownership, protection, step-up and state still refuse. An artifact row offers `drop` as the artifact list does (controller ruling M4). The namespace table list describes its rows with `CatalogService.describe_tables` (#622): `READ_TABLE` per row and `READ_ENVIRONMENT` per environment in one `permits_each` batch each (no audit event; an unreadable row is left out as before), one definitions read and one actions batch, and the rows, texts, translations, models, glossary terms, facts and retentions (one manifest read per environment) once per request; the `defined_by` rule is `_row_actions`' own, unchanged. Its result equals `describe_table` per row (pin: `test_describe_tables_batch.py`); its statements do not grow with plain tables (pins: `test_the_namespace_list_reads_the_definitions_once_however_many_tables`, `test_the_namespace_list_issues_as_many_statements_for_three_tables_as_for_one`). Still per row: a view's references and content gate, a not-published or kept table's message, and a modeled table's reference rights and newest checks. `with_row_actions` remains for callers that already hold descriptions; column-only callers pass `with_actions=False`. The create and undrop answers fill both through `row_actions`. `_row_actions` asks `READ_TABLE` in the same batch and names the file only to a reader of the row, whatever calls it (pin: `test_the_row_fill_names_no_file_to_a_caller_who_may_not_read_the_row`). The same module fills `actions` on `describe_table`, both dropped-table lists, the orphans, the artifacts and their versions; each row type is pinned against the service's own refusal (`test_row_actions.py`, the `..._actions_are_what_its_rights_allow` cases). |
| `GET /api/v1/tables/tree` | `READ_TABLE` per counted table | A node counts only readable tables. An environment is shown with `READ_ENVIRONMENT` or a readable table in it; a namespace with `READ_NAMESPACE` on its environment or a readable table in or beneath it (pins: `test_the_tree_counts_equal_the_list_for_each_node`, `test_the_tree_shows_empty_namespaces_only_to_a_reader_of_namespaces`, `test_the_tree_answers_counts_per_node`). |
| a missing `environment` | `READ_ENVIRONMENT` | `404` naming `lakana env list` only for a caller who may read environments; anyone else gets an empty page, as for one that exists (pins: `test_a_missing_environment_is_404_for_an_administrator`, `test_a_missing_environment_is_404_only_for_a_reader_of_environments`). |
| `GET /api/v1/tables/languages` | `READ_TABLE` per table; `READ_ENVIRONMENT` per glossary | `TableListing.text_languages`. The tags are the instance's main language plus the languages of the texts of the tables the caller holds `READ_TABLE` on (one read of the tables, one `permits_each` batch; an unreadable table adds nothing, not even its own language) and of the terms of each environment the caller holds `READ_ENVIRONMENT` on (decided per environment in one batch; a glossary of an unreadable environment adds nothing); a tag that is not canonical is left out. The route carries no `authorize` call and writes no audit event and no `AUTHORIZATION_DENIED`. An unknown `environment` is `404` (naming `lakana env list`) only for a caller who may read environments; anyone else gets the answer of an existing one (the main language only, plus what they may read). Pins: `test_table_listing.py` (`test_a_table_the_reader_may_not_read_adds_no_language`, `test_the_languages_hold_the_main_language_and_every_text_language`, `test_a_glossary_counts_only_where_the_reader_reads_the_environment`, `test_an_unknown_environment_is_not_found`, `test_the_languages_read_the_tables_once`), and in `test_catalog_routes.py` `test_the_languages_route_answers_the_readers_languages`, `test_the_languages_route_writes_no_audit_event`, `test_an_unknown_environment_is_404`. |

A forged, truncated or foreign cursor, or one of another sort, is a `422` (`Start the listing again without `cursor``), never a `500` (pins: `test_a_cursor_of_another_sort_is_422`, `test_a_cursor_of_another_sort_is_refused`). That holds for a forged integer key too: each is range-checked against its column (`health` a `SMALLINT`, `rows` and `size` a `BIGINT`) before the database sees it, which would otherwise refuse the comparison with a `DataError` (pins: `test_a_forged_integer_cursor_outside_its_column_is_refused`, `test_a_forged_integer_cursor_is_422`, `test_an_integer_cursor_is_read_or_refused_never_sent_out_of_range` on Postgres). Pins of the routes: `test_catalog_routes.py`, of the service: `test_table_listing.py`.

## Home: what a person's lists may show

`GET /api/v1/home/attention` (`lakana_core.home.attention.AttentionService`) and `GET /api/v1/home/work`
(`lakana_core.home.work.your_work`) answer any authenticated caller about themself. Every row is asked
with `permits` when the list is read, never `authorize`: reading a list is no attempt, so it writes no
audit event, and a refused right leaves a row out instead of answering `403` (pin:
`test_attention_writes_no_audit_event`). A revoked grant (on the environment or on one table), a dropped
table or a deleted environment makes the row disappear and nothing about the object is shown (pins:
`test_attention_drops_a_table_the_person_can_no_longer_read`,
`test_attention_drops_the_rows_of_one_table_whose_right_was_revoked`); only an administrator still sees
a dropped table's failed check, whose run still exists. Both lists, and `GET /api/v1/home/get-started`,
are a person's: a task or CI token is `403` (`A task or CI token cannot read or change a person's …; sign
in to the web interface or use a personal access token.`, `refuse_tokens`, as the interface-state
routes; not audited), even one of an administrator, whose grants `holds_instance_admin` reads without
the token's scope (pins: `test_a_task_or_ci_token_of_an_administrator_is_refused`,
`test_a_task_token_of_an_administrator_gets_no_home`). `GET /api/v1/status` answers such a token
without `detail`: it is asked with `permits(MANAGE_ENVIRONMENT)`, which applies the token's scope (pin:
`test_a_task_or_ci_token_of_an_administrator_gets_no_status_detail`).

| List | Who | Kinds and the right asked per row |
|---|---|---|
| Needs your attention | administrator (`holds_instance_admin`: `ADMIN` on the instance, as `whoami`'s `admin` for a person's own token or session; a task or CI token is refused here and is never `admin`, #542) | `run_failed` as for anyone else, which here is every environment, `table_late` (every table whose newest freshness row, `newest_freshness`, fired; candidates are the newest 200 tables whose newest freshness row is fired, ranked in one statement, since the sweep records a row only on a change), `check_failed` (the newest result of each check within 7 days, when failed or errored), `recovery_link_open` (`open_links`, as `LinkService.list_open`), `worker_lost` (heartbeat older than the lease by `db_now`, not replaced by a restart on its host: `replaced_by_restart`, shared with the instance status), `query_failed` (their own, as for anyone else). The `ADMIN` role holds every right these need, so nothing more is asked. |
| Needs your attention | anyone (every caller who is not an administrator; the administrator's row above lists the same `run_failed`) | `run_failed`: the newest finished run of each environment, repository and job (a run outside a job ranks with its repository's), when it failed within 7 days, so a later success or cancelled run hides an earlier failure; only in the environments where `READ_ENVIRONMENT` holds (everyone who may read the environment, as the runs list; `RUN` alone lists nothing), asked in one `permits_each` batch over the live environments (`lakana_core.runs.failed`: `run_environments`, `failed_runs`, shared with `GET /api/v1/runs/failed`, so the two never disagree; pins: `test_a_reader_of_the_environment_sees_its_failed_jobs`, `test_home_and_the_failed_list_agree_for_a_reader_of_one_environment`, `test_run_alone_does_not_list_the_environments_failures`, `test_the_environments_are_asked_in_one_batch`). The title is the job, or the repository for a run of no job. `deploy_failed`: the newest finished deploy or rollback (dry runs left out) of each environment and repository, when it failed within 7 days, in the same `run_environments` (the deploy history's right, `READ_ENVIRONMENT`; pin: `test_a_reader_sees_failed_deploys_only_where_they_may_read_the_environment`); titled with the repository, never the deploy's error message. A failed run, deploy or check carries `count` and `since`, its failures in a row within 7 days, from the same ranked rows (`failure_streaks`), so a count never reaches past the rows its reader may see. |
| Failed runs (`GET /api/v1/runs/failed`, not a Home list: any caller, a task or CI token too, within its scope) | anyone | The same `failed_runs` rows as Home's `run_failed`, newest end first, in pages of `limit` with `next_cursor`; an environment the caller may not read is left out, never a `403` or `404`. With `environment`, `authorize(READ_ENVIRONMENT)` first, as `list_runs_page` (`403` audited, `404` for an unknown environment). Each row adds the run's first failed task (`failed`, earliest `finished_at`, then asset) and its `failure` (codes and sentences only, `unknown` kept), or null for a run-level failure whose `run.error_message` is the why, and `run.actions` from one `permits_each` over the page's environments (pins: `test_get_failed_runs_answers_items_with_task_failure_and_actions`, `test_get_failed_runs_without_any_right_is_an_empty_list`, `test_failed_page_with_an_environment_you_may_not_read_is_refused`). |
| Runs of every environment (`GET /api/v1/runs`; the per-environment `GET /api/v1/environments/{env}/runs` needs `READ_ENVIRONMENT` as well) | anyone | `list_all_runs_page` without `environment` reads the live environments once through `run_environments`, which asks `READ_ENVIRONMENT` on each in one `permits_each` batch, then pages the runs of those environments in one statement, `created_at desc, id desc`, with the `all-runs` cursor kind (a cursor of the per-environment list is a `422`, and the reverse). An environment the caller may not read is left out, so without `environment` it is never a `403` or `404`; with `environment` it is `list_runs_page`: `authorize(READ_ENVIRONMENT)` first (`403` audited, `404` for an unknown environment). |
| Deploys of every environment (`GET /api/v1/deploys`; the per-environment `GET /api/v1/environments/{env}/deploys` needs `READ_ENVIRONMENT` as well) | anyone | `DeployService.list_all_deploys_page` without `environment` reads the live environments once and asks `READ_ENVIRONMENT` on each in one `permits_each` batch (`run_environments`, shared with the runs lists), then pages the deploys of those environments in one statement, `created_at desc, id desc`, with the `all-deploys` cursor kind (a cursor of the per-environment list is a `422`, and the reverse). An environment the caller may not read is left out, so without `environment` it is never a `403` or `404`; with `environment` it is `history_page`: `authorize(READ_ENVIRONMENT)` first (`403` audited, `404` for an unknown environment). Each item's `actions` come from one `operator_rights_each` batch over the page's environments; `jobs` is null in the listing (pins: `test_all_deploys_skips_environments_you_may_not_read`, `test_all_deploys_asks_the_environments_in_one_batch`, `test_get_all_deploys_without_any_right_is_an_empty_page`). |
| Needs your attention | anyone else | `table_late` and `check_failed` only among the tables they read within 7 days (`table_reads`) or opened (`recent_opens`), each kept while `READ_TABLE` holds on it now (one `permits_each` for all of them: a fixed number of statements per environment, however many tables; pin: `test_a_readers_attention_costs_the_same_for_five_tables_or_forty`); a check also needs `READ_ENVIRONMENT` (the check list's right) and is left out when it is a generated reference check whose target they may not read (`ReferenceCheckFilter`, as `check list`). `query_failed`: their own failed ad-hoc queries within 7 days (`task_run_id IS NULL`; a pipeline's query is its run's failure), only where they still hold `SUBMIT_QUERY`, as the query's own page shows it only to its submitter. No links or workers. |
| Your work | a caller with `may_deploy_somewhere` | The repositories they created (`created_by`) or deployed (`deploy_runs.principal_id`); environments and jobs (`JobService.list`, asked only after `permits(READ_ENVIRONMENT)`) only where they may read the environment; nothing without a readable environment (the repository listing's right). Anyone else gets two empty lists. |

A row's `title` is a name: a job (the repository for a run of no job or a failed deploy), a dotted table name, a check's
name, `Query` and the first eight characters of its id, the principal a recovery link signs in, a
worker's host. Never a value, a check's error text, a run's error message or SQL (pin:
`test_attention_titles_carry_no_values_or_sql`). Its `ref` is a run's id (a failed run or check), a
deploy's id, a dotted table name, a query's id, a link's id or a worker's id, so a row never points at a page its
reader cannot open. Each source reads at most 200 rows, newest first; the merged list is
paged by `limit` and `next_cursor`, Your work at 20 repositories and 20 jobs.

## Profile pictures (M7 part 2)

`PUT/GET/DELETE /api/v1/principals/{name}/picture` (`lakana_core.identity.pictures`,
`lakana_server.api.platform.pictures`). An upload is untrusted bytes handed to Pillow's native
decoders, so the decode is fenced in and what is stored is never the upload.

- **Who.** Setting is self only (`require_self`: `403 You can only read and change your own
  profile picture.` for another name). Removing: one's own, or anyone's with `MANAGE_PRINCIPAL` on
  the instance (`authorize`, so a refusal is audited as any denial). Reading: one's own always;
  another person's for a caller with any grant (`GrantService.has_any_grant`) or `ADMIN`; anyone
  else `403 Pictures are shown to people who have access.` (not audited: the caller asked about
  nothing they may not know). A missing person and a person without a picture are the same `404`.
  A task or CI token is `403` on all three (`refuse_tokens`), as on the other per-person routes.
  No step-up: a picture grants and removes no access (`NO_STEP_UP`). Audited:
  `PROFILE_PICTURE_SET` (`principal`), `PROFILE_PICTURE_REMOVED` (`principal`, and `by` when an
  administrator removed another person's; both shown fields); a removal of nothing records nothing.
  Pins: `test_set_is_self_only`, `test_get_is_for_people_with_access`,
  `test_admin_may_remove_anothers_picture_and_it_is_audited`, `test_a_task_token_may_not_read_a_picture`.
- **Before a byte is read.** The route is `async` and `@streams_its_own_body`: it checks the caller
  and the `Content-Type` first (`check_can_set`; `415 Use a JPEG, PNG or WebP image. SVG and other
  formats are refused.`), refuses a declared `Content-Length` over 5 MiB, then reads the stream and
  stops at 5 MiB + 1 byte (`413 The picture is larger than 5 MB. Choose a smaller image or crop it
  first.`), within 120 s (`PICTURE_READ_TIMEOUT_SECONDS`) or the shorter append read timeout, so
  two slow uploaders hold both slots for at most two minutes of reading (pin:
  `test_a_picture_has_its_own_shorter_deadline_than_an_append`). Nothing beyond 5 MiB is ever
  buffered (pin:
  `test_over_five_megabytes_is_refused_naming_the_limit`, chunked and declared).
- **Two at a time, refused rather than queued.** Before the body is read the route takes one of
  `PICTURE_DECODE_SLOTS` (2) per process and the caller's place (one upload per person), as the
  manifest route does (`lakana_server.concurrency.hold_one_per_principal`): a second upload of the
  same person is `429 Another picture upload of yours is still in progress. Wait for it to finish,
  then try again.`, and one while both slots are taken `503 The server is busy with other picture
  uploads. Try again in a moment.`, both with `Retry-After: 1`. So no request waits holding a
  body and a database connection; two slow uploaders of different people hold the slots for at
  most the read timeout (pins: `test_a_second_upload_of_the_same_person_is_429_before_its_body_is_read`,
  `test_an_upload_when_every_decode_slot_is_taken_is_503_before_its_body_is_read`,
  `test_the_hold_is_given_back_however_the_upload_ends`).
- **The decode.** In the threadpool (`run_in_threadpool`). The bytes are
  opened with `Image.open(..., formats=[the one format the media type names])`: the content decides,
  never a filename, and an SVG, HTML or GIF sent as `image/png` is `422` (pins:
  `test_an_svg_named_as_a_png_is_refused`, `test_bytes_that_are_not_the_declared_type_are_refused`).
  The declared width x height is checked against 40 megapixels on the header, before any decode,
  with its own `422` naming the limit and to scale the picture down (pin: `test_a_huge_declared_size_is_refused_by_lakanas_own_check_without_decoding`, `load` never
  called). Nothing process-wide is changed: Pillow's `MAX_IMAGE_PIXELS` stays at its default
  (about 89 million pixels), and a local `warnings.catch_warnings()` turns its
  `DecompressionBombWarning` into that same pixel refusal, as its bomb error (pins: `test_a_decompression_bomb_is_refused`,
  `test_pillows_bomb_warning_is_the_same_refusal`,
  `test_importing_pictures_changes_no_process_wide_pillow_or_warning_setting`). A JPEG is decoded
  at a reduced scale (`draft`). The picture is converted to RGB, or RGBA with transparency, before
  a large one is reduced by a whole factor (`reduce` refuses palette, 1-bit and 16-bit images; pin:
  `test_large_palette_bilevel_and_sixteen_bit_pngs_are_read`), the decoded original closed, and
  turned afterwards. Peak memory per slot for 40 megapixels: about 160 MB (RGB, which Pillow keeps
  at 4 bytes a pixel), about 320 MB with transparency (`reduce` premultiplies RGBA in a second
  full copy); 640 MB for both slots at worst. Only the first
  frame of an animation is read. `LOAD_TRUNCATED_IMAGES` stays false: a truncated file is `422`.
  Every Pillow failure (`OSError`, `ValueError`, `EOFError`, `SyntaxError`, `struct.error`) is one `422` naming the formats and the next step; a fuzz pin flips bytes of a
  PNG and asserts nothing else escapes (`test_garbage_and_flipped_bytes_never_escape_as_another_error`).
- **Re-encoding is the metadata strip.** The EXIF orientation is applied (`ImageOps.exif_transpose`),
  the square cut from the centre (`ImageOps.fit`, 256 x 256), and the pixels copied into a new
  image (`Image.frombytes`) before saving as WebP quality 85: `convert`, `resize` and `fit` carry the
  upload's `info` (EXIF with GPS, XMP, ICC profile, comments) along, and the WebP writer would save
  some of it. No EXIF, XMP, ICC, comment, trailing bytes or second frame survives (pins:
  `test_exif_orientation_applied_and_metadata_gone`, `test_a_polyglot_keeps_nothing_but_pixels`,
  `test_only_the_first_frame_of_an_animation_is_kept`). The etag is the SHA-256 of the stored WebP.
- **Serving.** Only the stored WebP, as `image/webp`, with `ETag`, `Cache-Control: private,
  max-age=86400`, `X-Content-Type-Options: nosniff` and `Content-Security-Policy: default-src
  'none'; sandbox` (inert if opened as a document), on the 304 for `If-None-Match` too (pin:
  `test_picture_response_headers_and_304`). Reads need the caller's credential and, from a browser,
  the CSRF header, so the interface fetches the picture and shows it as a `blob:` URL.
- **Residual.** Pillow's decoders (libjpeg-turbo, libpng/zlib, libwebp) are native code: a memory
  bug in one is reachable by any signed-in person. The format allow-list keeps every other decoder
  (TIFF, JPEG 2000, AVIF, PSD...) unreachable, and Dependabot keeps Pillow current. Colours of a
  wide-gamut (Display P3) photo shift slightly, as the ICC profile is dropped, not converted.

## Jobs: who may start, pause and resume (M5d-b)

A job is a named selection in the manifest; starting one is starting a run, so it has the run's
rules, not rules of its own.

| Action | Needs | Notes |
|---|---|---|
| Start by hand or through the API (`POST .../jobs/{job}/runs`) | `RUN` on the environment, checked first | The same call as `lakana run` (`RunService.prepare_start`): the run principal is the bound service account, or in a protected environment without one the refusal of `lakana run`; in an unprotected one the caller. A paused job can be started. `trigger` is `api` when the caller is a service account and `manual` otherwise, set by core from the principal, never taken from the request. A task token never reaches the route (`RUN` is not in `TASK_TOKEN_ACTIONS`). |
| Test a job's webhook (`.../jobs/{job}/notify-test`) | `DEPLOY` on the environment | Queues one delivery of the event `test` (no run). Audited in the same transaction (`NOTIFICATION_TESTED`; `detail`: `repository`, `job`, `environment`, `delivery_id`; never the URL or the secret). Reading it back (`GET .../notifications/{id}`) needs `DEPLOY`, `RUN` or `READ_ENVIRONMENT`: a test has no run, so the run-read rule alone would lock out the deployer who started it, and its `last_result` is one of the fixed reasons. A holder of the deploy right can therefore read any delivery in the environment; each holds only fixed reasons. The run view's `notifications` follow the run-read rule. |
| Pause and resume (`.../pause`, `.../resume`) | `DEPLOY` on the environment | `DEPLOY` is environment-scoped, not per repository: a holder can pause and resume the jobs of every repository there. Audited in the same transaction (`JOB_PAUSED`, `JOB_RESUMED`; `detail`: `repository`, `job`); pausing a paused job or resuming one that is not paused changes nothing and writes no event. A job without a schedule refuses a pause. |
| List and show (`GET .../jobs`, `GET .../jobs/{job}`) | `READ_ENVIRONMENT` | Filtered as the deploy views are: all or nothing for the environment. `show` is `list` filtered to one name; its `triggers` (schedule, on demand) are read from the same view. `notify` (`format`, `events`) is read by every reader; its `secret` (the secret's name) only for `DEPLOY` on the environment and never a CI token (`OperatorRights.deploy`), and the key is absent, not `null`, for anyone else; the webhook URL is never read for this (pin: `test_notify_secret_is_absent_not_null_without_deploy`). `commit_sha` and `source_url` (`browse_url` of `lakana.yaml` at the commit) carry nothing of the file. `paused_by` (the name of the principal that paused the schedule, null once it is deleted) and `paused_at` go to every reader, as a run's `triggered_by` and a deploy's `submitted_by` do; only while the schedule is paused, and a resume clears them (pin: `test_a_paused_job_names_who_paused_it_and_since_when_to_every_reader`). |
| A start after a deploy (`on_deploy: true`, #102) | `RUN` on the environment, of the principal that deployed (`deploy_runs.principal_id`), checked first | The worker calls `JobService.start(deployer, ..., trigger=DEPLOY)` after `record_deploy` committed (`jobs/on_deploy.py`), through the worker's `AuditingAuthorization`: a refusal is `AUTHORIZATION_DENIED` and becomes the outcome `not_started`/`lacks_run` on the deploy run (`deploy_runs.job_starts_json`); the deploy is never rolled back. Run principal, protection, waiting start and audit are a start by hand's (`RUN_STARTED`/`JOB_START_WAITING` with trigger `deploy`, actor the deployer; a waiting one is checked again as `on_demand`). Only a deploy whose pointer moved to another project version stores the starts (`record_deploy`, same transaction as the swap); a dry run, a rollback, a failed deploy and a deploy of the current commit store none. A CI deploy is checked **with** the token's scope (`run_deploy` passes `authorize_deploy`'s `CiScope` on). Its rule's opt-in `start_on_deploy_jobs` (default off; `CiTrustRuleService`, `ADMIN` only, audited, raises the revision) is the only grant: `start_jobs_after_deploy` marks the scope `starting_deploy_jobs` (never set from a request) and `GrantAuthorization._ci_deploy_job_start` then allows `RUN` on the scope's own environment, without the account's grants; without the opt-in `_ci_scope_refusal` refuses it and the job is `not_started`/`lacks_run`, with a message naming the setting. `RUN_STARTED` carries `ci_rule_id` and `allowed_by: start_on_deploy_jobs`; the immediate start resolves the token again after the deploy committed, right before each job's start (`_recheck`, `deploy_jobs_scope`: same revision, the rule's repository), never the scope of the claim, else that job and every later one is `not_started`/`lacks_run` and audited `JOB_START_DROPPED` (`requester_lacks_run`, actor none, `ci_rule_id`); a parked start stores `ci_rule_id` and `ci_token_id` and is resolved the same way when it starts, else dropped as `requester_lacks_run`. A rule-allowed start also needs the job to be `on_deploy` in the project version it runs (`RunService.prepare_start` raises `NotOnDeploy`), else it is dropped and audited `JOB_START_DROPPED` with reason `not_on_deploy` (a deploy by hand may have moved the pointer meanwhile). A CI request that merges into a waiting scheduled start keeps `ci_rule_id` and `allowed_by` in its `JOB_START_WAITING` detail (`test_ci_deploy_jobs.py`, `test_deploy_ci_token.py`, `test_ci_deploy_jobs_postgres_integration.py`). A deployer deactivated since the claim, checked before each start, starts nothing more (`refused`, audited `JOB_START_DROPPED` with `requester_inactive`), also with a bound run principal. The jobs are read from the project version made current (`version.manifest_json`). A start still `pending` a lease after `finished_at` is shown as `lost`, never retried. Pins: `test_jobs_on_deploy.py`, the worker's `test_deploy.py`, `test_jobs_integration.py`. |
| A scheduled start | none: no caller | The deploy that declared the schedule and the binding of the run principal are the authorization. It writes only as the bound principal (`_choose_run_as(..., bound_only=True)`), never as a caller, and refuses without one. `RUN_STARTED` is attributed to that principal. |

A start that meets an active run does not run. It becomes the one waiting start of the job
(`job_schedules.pending_start`), parked and audited (`JOB_START_WAITING`: `repository`, `job`,
`trigger`, `waits_for_run_id`, `merged`, `replaced`, attributed to the caller or, for a schedule,
to the bound principal) in one transaction. **Lock order is a deploy's:** the deployment's pointer
first (`lock_deployment`, which raises `DeploymentMoved` if it moved, and the start reads it again),
the manifest read after it, the schedule row `FOR UPDATE` last. A row is never created outside the
deploy sync: a job a deploy removed meanwhile is a 404 and leaves no row and no waiting start
(`test_jobs_integration.py` holds a start before its park and a deploy at its `DELETE`, on
Postgres). Merging: a start by hand that meets a waiting *scheduled* start only raises `merged`,
and the run is the scheduled one (attributed to the bound service account, `trigger=schedule`;
the person's request is in `JOB_START_WAITING`); any other start replaces the waiting one, so the
run is attributed to the latest requester, and `replaced` holds the one it displaced.

**A waiting start is checked again when it starts** (`JobService.start_waiting`, one transaction:
pointer, row, checks, run). For `on_demand` and `deploy` the requester must exist, be active and pass
`GrantAuthorization.permits(requester, RUN, environment)`; the run principal is chosen again by
`_choose_run_as` (a protected environment needs the binding; an unprotected one without a binding
runs as the requester). A scheduled start uses only the bound principal. A start that fails a
check, or whose job left the manifest or whose selection matches nothing, is cleared and
audited as `JOB_START_DROPPED` with a `reason` (`requester_inactive`, `requester_lacks_run`,
`no_run_principal`, `run_principal_unusable` (the bound principal is inactive or not a service
account), `job_removed`, `selection_invalid`, `unreadable`, `not_on_deploy` (a CI deploy's start
whose job is no longer `on_deploy` in the current version)). The system drops it, so the event
has no actor; the requester is in `detail.requested_by`. So a request of a principal who was
cut off never runs, never runs as the bound account, and never blocks the project's other
waiting starts. A busy project leaves the start alone. A binding that changes to another service
account runs the start as the new one; a deploy that changes the job's selection runs the new
selection (RUN is per environment, not per selection).

**The scheduler fires in two transactions** (`lakana_core.jobs.scheduler`, called by the leader
after the run engine's tick). `JobService.book_fire` takes the pointer, then the schedule row,
checks again that the job is in the current manifest with a schedule, is not paused and is due on
the database's clock, and records the fire (`job_fires`, unique on schedule and time,
`last_fired_for`, `next_fire_at`) before committing; the lock is released before
`JobService.start` runs in its own transaction, so the scheduler never holds the row while a
deploy waits for it. A time is consumed whatever follows. If its start then fails, the event
`JOB_START_DROPPED` (no actor, `trigger=schedule`, `scheduled_for`, a `reason`:
`run_principal_unusable`, `selection_invalid`, `job_removed` or `error`) says why; with no bound
principal nothing starts, nothing fires in a burst later, and `lakana job list` shows the state
instead of an event per day. `job_fires.run_id` is set when the run starts, also when a parked
fire starts later through `start_waiting`; it is null while the fire waits and when it never
ran. `JOB_START_WAITING` and `JOB_START_DROPPED` are built by one function
(`jobs/audit.py:start_detail`) and always carry `repository`, `job`, `trigger`, `requested_by`,
`scheduled_for`, `missed` and `merged`, which describe the start that waits (or is dropped),
plus `waits_for_run_id`, `request_trigger` and `replaced` (waiting) or `reason` (dropped).
`request_trigger` is the trigger of the request that was parked or merged; the actor of a
waiting event is its requester, so a person's request that merges into a scheduled start stays
on record there. A deploy or an undeploy that deletes a waiting start writes
`JOB_START_DROPPED` too (`job_removed`, `undeployed`; no actor), in the same transaction as the
deploy or the undeploy.

**The leader's step is bounded.** The run engine's tick comes first, so the job steps must not
hold it up. On PostgreSQL every transaction of the job steps runs `SET LOCAL lock_timeout`
(`LOCK_WAIT_SECONDS`, 2 s) when it begins: a stuck holder of the deployment's pointer (a
connection that stalled mid-deploy) makes a booking or a waiting start give up, with one warning
a minute per schedule, and the next tick tries again; a start that fails after its time was
booked is audited as above. After a lock timeout the tick leaves that project's other schedules
and waiting starts to the next one, so one stuck deployment cannot use the time of the others: `fire_due` hands the projects it found
stuck to `start_waiting_jobs(skip=...)`, and a project that timed out within the last minute is
served after the others.
The time of a tick is also checked between two schedules
(`TICK_BUDGET_SECONDS`), so a step takes at most the budget plus the schedule in progress.
A scheduled fire writes only as the bound principal; a waiting start by hand is checked again as
described above and, in an unprotected environment without a binding, runs as its requester.

## Protected-environment write lockdown (M5c1)

In an environment with `is_protected`, `lakana_core.runs.lockdown.ProtectedWriteGuard` refuses
every catalog mutation the caller's grants would otherwise allow (403, audited
`PROTECTED_WRITE_DENIED`; a caller without the grant gets the ordinary denial first, audited
`AUTHORIZATION_DENIED`, and learns nothing about protection), unless:

- **it runs inside a running task run of that environment.** The run context is
  `PrincipalRef.run_context`, which only `lakana_worker.pipeline.run_one` (for a SQL task's write
  run), token authentication (below) and `lakana_worker.task_checks._set_back` (the claim form, for the
  rollback after a failed check: "Checks and the rollback (M5d-a)" below) set. The worker sets it from
  `QueryRun.task_run_id` — a column no REST schema accepts — together with the executing
  `QueryRun.id` (`RunContext.query_run_id`). The guard re-reads the database: the task run is
  `running` and its current `query_run_id` is the claimed one (a superseded or zombie attempt
  holds nothing), its run is in this environment, `running`, not `cancel_requested`, and bound
  (`run_as_principal_id`) to the acting principal. It then allows only `write`/`append`/`commit`/`create_view`
  on the task's own asset, and `create_namespace` of an ancestor of it. The check runs again
  right before the commit (`ProtectedWriteGuard.record_pending`) with the task run and run rows read
  `FOR SHARE`, so a scheduler reclaim or a cancellation that lands between the first check and the
  commit either is seen (the write is refused, audited) or waits until the write has committed. Never add a request field,
  header or token claim that sets `run_context`; a task token is verified here, not trusted.
  M5c2a adds a second form: a task token bound to one Python task attempt carries
  `RunContext(task_run_id, claim)`, set by `TaskTokenService.verify` from the database (never from
  the request). The guard re-reads the task run (`running`, same `claim_count`), its run (this
  environment, `running`, not cancel-requested, bound to the acting principal) and, unlike the
  M5c1 form, holds the write to the task's own asset whether or not the environment is
  protected. A context with both forms or neither covers nothing. A query submitted with a bound token is stamped with
  `QueryRun.task_run_id`, and the worker rebuilds the claim form from the re-resolved token, so
  a write statement in it is judged by the same guard.
  **One exception to the cancel request.** A run asked to cancel refuses every task write, with
  one exception: a claim-form context passes when the task row has `setting_back`, the
  operation is `WriteOperation.COMMIT`, the target is the task's own asset, and the caller
  declared the commit the internal rollback of a set-back (`ProtectedWriteGuard.check(...,
  rollback=True)`, carried on `_RunWrite` into the `record_pending` re-check under lock). Only
  the catalog service says so: `roll_back` at both its checks, and `commit_table` with
  `internal_rollback`, which the REST router never sets. Setting the table back is the cancel's
  own work. A plain `commit_table`, whether from REST or the SDK, is refused with today's text.
  Two further facts keep REST and tokens out of the exception: `_resolve_bound` refuses a
  cancel-requested run, so no bound task token verifies or is minted there, and a set-back
  claim mints no token because the worker sets back in-process. The authority is the
  `task_runs` row the guard reads (`FOR SHARE` in `record_pending`), never the `RunContext`, and
  only the scheduler (`store._apply_task`, with its own evidence) and the worker's own record
  of its end (`record_attempt`, under the claim it holds, on the locked row's evidence: a cancel
  after a write, or a memory stop of a task that may have written) set that flag. Every other
  check stays: the claim counter (a worker of an earlier claim is fenced out), a `running`
  task and run, the run's principal and the task's own asset. Any other operation, or another
  table, is refused with today's text. The claim path (`_take`) and the lease keeper treat the
  flag the same way, so a cancel request neither stops the claim nor signals the keeper.
- **or it carries a break-glass reason** (10–500 characters, one line: a control, format, surrogate
  or private-use character (`Cc`/`Cf`/`Cs`/`Co` — newline, escape, bidi or zero-width) and a line
  or paragraph separator (U+2028/U+2029) are refused, since the reason is printed from the audit
  log; unassigned `Cn` is not, as it depends on the build's Unicode tables) and the principal holds
  `MANAGE_ENVIRONMENT` on the environment. Grants and policies still apply. `BREAK_GLASS_WRITE` is
  recorded once per (environment, target) per service instance, in the write's own transaction,
  right before the commit that lands it (`ProtectedWriteGuard.record_pending`) — never for a write
  the operation's grant check then refuses; a
  queued SQL write carries the reason on `QueryRun.break_glass_reason`, checked at submission and
  again (and audited) when the worker executes it.

The guard runs right after the operation's own authorization in every `CatalogService` mutation
(by design), so a caller without the grant gets the ordinary 403
or 404 and never learns whether the environment is protected:
`create_namespace`, `drop_namespace`, `update_namespace_properties`, `create_table`,
`create_external_table`, `append`, `write_batches`, `commit_table` (except
`action=MAINTAIN_TABLE`), `create_or_replace_view`, `drop_table`, `rename_table`; and of
`QueryService.submit_write`. **A new mutation method must call it too** — the Iceberg REST catalog
reaches the same methods and so is covered, and has no break-glass. Maintenance, reads and
governance (grants, policies, secrets, repositories, deployments) are not affected.
`commit_table(action=MAINTAIN_TABLE)` skips the guard only structurally: it accepts snapshot
expiry updates and the removal of a ref named like a failed check's tag
(`lakana-check-failed-<run id>`, which maintenance removes after seven days) and nothing else, and never lands a break-glass row an earlier write left pending.
With `compaction=<run id>`, which only code in the process can pass, it accepts instead exactly one
`replace` snapshot on top of the current one, made current, under the same schema, with as many rows added as
removed and the same total (`compaction.check_compaction`), and only on a published table without a failed
check. `stamp_snapshots` writes the mark there and removes it from every other commit, so a rule that is
relaxed for a compaction (pins, the kept verdict, the retention's clock) asks for the mark, never for the
operation.
`CatalogService.compact` commits nothing it has not read again: `row_compare` compares every value of the new files
with the replaced ones, in order, without the conversion that wrote them. For a caller with MAINTAIN_TABLE who may not see
the table's state, its answer names neither the state of the checks nor a column (`_waits_for_checks`, `_columns_withheld`).
What it holds in memory follows its own limits (`rewrite.LARGEST_TARGET`, `PASS_BYTES`). It reads a file in batches of about
`small_batches.BATCH_BYTES`, and leaves out one that takes more than a new file may hold: by its footer, or by what its pages
state (`page_headers`), before a value is read. A file whose pages do not add up is left out as well. Columns of the table that a file lacks count as
if it had them, because a copy fills them with NULL (`same_rows.null_bits`), and a pass takes fewer files of a table with many
columns (`rewrite.PASS_FIELDS`).
It needs MAINTAIN_TABLE and SUBMIT_QUERY, asked when it is queued, and MAINTAIN_TABLE again when it runs. Each committed pass is one
`TABLE_COMPACTED` event in the commit's own transaction; a commit whose outcome nothing can tell is one with `outcome: unknown`.
Targets are compared as tuples of namespace parts and table name, never as dotted strings, so a
legacy dotted component (`["bronze", "x.y"]`) cannot pass for `bronze.x.y`. A refusal rolls back the caller's uncommitted state before it
audits `PROTECTED_WRITE_DENIED`, so a half-built write's audit and lineage rows never persist.

**A run context is verified in every environment, protected or not.** In an unprotected
environment the guard checks the same liveness (task run `running` with the claimed
`query_run_id`, run `running`, not `cancel_requested`, bound to the acting principal), at `check`
and again `FOR SHARE` in `record_pending`, but not the asset (the M5c1 form): the write's scope is
left to grants, as for any write there. The claim form (a bound task token) is held to the task's
own asset whether or not the environment is protected. Maintenance never reaches the guard, so a bound token's
restriction on that path rests on authorization (`MAINTAIN_TABLE` is not in its allow-list). A stale context is refused with the neutral "This task attempt was
superseded" (audited `PROTECTED_WRITE_DENIED`, `protected: false`), so a stalled worker can never
commit over the attempt that replaced it. A live claim-form attempt that reaches past its own
asset in an unprotected environment is not stale and is not called so: it gets `OTHER_ASSET_MESSAGE`
("Task '<asset>' may not touch '<target>' (<operation>): a task only writes its own asset. Do this
outside the task."), audited with `reason: other_asset`; an operation the task may not do to its
own asset (drop or delete an artifact, drop or rename a table) gets `OWN_ASSET_MESSAGE` ("Task
'<asset>' may not do '<operation>' to its own asset; a task may only materialize its own asset:
for a table, <list>; for an artifact, <list>. Do this outside the task." For a namespace that has
the asset's name the subject reads "a namespace with its own asset's name"; the list is the same
for every task, since the guard does not know the kind at that point), audited with
`reason: own_asset_operation`; in a
protected environment both still get the protected message. Writes without a run context in an unprotected
environment are not affected. `run_one` starts a run, and refuses one before execution (deleted or
inactive principal, invalid task token), only while it is `QUEUED` or `RUNNING`, and writes its
final status with `UPDATE … WHERE status = 'RUNNING'` (rolling back the attempt's own unflushed and
flushed fields when that matches nothing), so the scheduler's reclaim stamp (`FAILED`) and its
message always stand. A SQL task's write that committed before the reclaim got its locks, or
whose worker died before recording the attempt, is found by the reclaim through its evidence and
the task ends `succeeded`, not rerun ("A task whose write committed is not run again"
below; a task whose asset has checks is the exception: "Checks and the rollback (M5d-a)"). What remains is **at-least-once execution** for a Python task, whose own table writes
carry no evidence on a write run of the task, and for a worker that dies before its write
commits: such a task is rerun, so its writes must stay idempotent per attempt (`replace`,
incremental watermarks).

### The write fence (M5c3b)

A worker frozen for longer than the lease (a paused VM, SIGSTOP, a suspended laptop) wakes after
its run was ended and the user was told to run it again. It must not then commit a table write.
`run_one` therefore sets `PrincipalRef.write_fence = WriteFence(query_run_id, worker_id)` for
every run it executes, and `ProtectedWriteGuard.record_pending` holds the write to it: the
commit lands only while that query run is still `RUNNING` under that `worker_id`
(`IS NOT DISTINCT FROM`, so a run claimed without an id passes its own fence). Otherwise it
raises `WriteFenceRefused` (a `PermissionDenied` with `WRITE_FENCE_MESSAGE`), rolls back the
write's uncommitted work and audits nothing: whoever ended the run audited that.

- **Same transaction as the pointer swap.** `record_pending` runs right before the `commit()` of
  `commit_table`, `_publish_table` (create), the empty append and `create_or_replace_view`;
  nothing slow follows it. The fence is one `UPDATE query_runs ... WHERE id AND status =
  'RUNNING' AND worker_id IS NOT DISTINCT FROM ...` that also writes the evidence
  (`rows_written`, `snapshot_id`, `target_table_id`). On Postgres it takes the row lock until
  the commit, so a sweep or a cancel that ended the run either committed first (the fence sees
  it) or waits and then finds a run that has its evidence. On SQLite there are no row locks; the
  `WHERE` clause is the check and one process writes at a time. A write without a noted result
  falls back to `SELECT ... FOR SHARE`.
- **Evidence lives with the fence, not in `_record_write`.** `_record_write` runs before the
  metadata file is uploaded; an `UPDATE` of the run there would hold its lock across object-store
  I/O and block the memory watchdog, a cancel and the sweep. It only calls
  `ProtectedWriteGuard.note_result`; `record_pending` writes it. A `RUNNING` run with
  `rows_written IS NOT NULL` has committed its write.
- **Lock order:** task run, run, then query run (`store._apply_task` order). The fence is checked
  after the run context's verification, so a task's SQL write must pass both its `claim_count`
  check and its fence.
- **Not fenced:** maintenance commits, because running maintenance a second time is safe
  (expiry is a compare-and-swap on the metadata location; orphan removal re-reads the pointer
  and is skipped while a write into the table is `RUNNING`; it appends nothing); also
  `ensure_namespaces`, a Python task's own table write through the REST API (#49) and the
  orphaned result file of a late read. A refused write's own data files are deleted by the
  existing clean-up of `write_batches`/`_write_new_table`; only the metadata file that
  `commit_table` already wrote stays, as an orphan.
- **The clean-up of a failed write never deletes a write that landed.** The commit can
  reach the database and fail only on the way back (a dropped connection, code after
  `session.commit()`); the table's new snapshot then names the write's files. When the failure is
  not a `LakanaError` (those are raised before the commit) and the commit was sent
  (`CatalogService._commit_sent`, set right before `session.commit()` in `commit_table` and
  `_publish_table`), the three clean-ups (`write_batches`, `_write_new_table`, `append`) go
  through `CatalogService._settle_failed_write`: roll back, then read the table fresh on the new
  transaction (the stored `metadata_location` of the `tables` row, never the session's objects,
  then the metadata file: does it list the snapshot this write produced). **Landed:** keep every
  file, return the write's result (reported as committed). **Not landed:** delete as before.
  **The check fails or times out:** keep every file and raise `WriteOutcomeUnknownError` (read
  the table with `lakana sql`, `lakana query status`). A pipeline task counts it as a permanent
  failure (a `LakanaError`), so it is not retried on its own, and a worker's run that already
  shows the evidence is stamped `SUCCEEDED` anyway (below), which is what makes "look at the
  query" an honest instruction. The pointer is read **with `FOR SHARE`** on Postgres
  (`SET LOCAL lock_timeout`, `LOCK_TIMEOUT_SECONDS`): a plain read cannot see a backend that is
  still inside its `COMMIT`, so a commit that was sent, answered with an error and applied late
  would be judged "not landed" and its files deleted; the transaction that moves the pointer
  holds the row's lock, so the locking read waits for it and reads the final row (proved by
  `test_the_check_after_a_failed_commit_waits_for_a_commit_still_in_flight`). A timeout is
  "unknown", never "not landed". A **create** has no row to lock: if its failure came from the
  commit and the table is not visible, the location is kept and the outcome is unknown
  (an unreferenced location; there is no table for `lakana table maintain`, and nothing else
  removes it yet). A failure before the commit was sent, a write that produced no snapshot (an
  append of no rows) and a replace's old files need no check: a replace deletes no old file on
  any path. The check leaves no transaction open on the session. Orphans of a write into an
  existing table are removed by `lakana table maintain`. No residual remains for the plain
  commit race on Postgres; on any database, a commit applied later than the lock timeout after
  it was sent is the one case left, and then the outcome is reported as unknown.
- **Other locks on the run's row.** On Postgres the lineage edge's foreign key takes
  `FOR KEY SHARE` on the run's row when the edge is flushed, which is before the metadata file
  is read and written. That lock does not block a cancel's or the watchdog's `UPDATE`, and not
  the fence's own later `UPDATE` in the same transaction; it does make a
  `FOR UPDATE SKIP LOCKED` reader pass the row by (the sweep reads `FOR NO KEY UPDATE SKIP LOCKED`,
  which a key-share lock does not block). The exclusive lock proper is taken only by
  the fence, right before the commit.
- **A noted result belongs to one fence.** `note_result` remembers the fence in effect;
  `record_pending` uses the note only under that same fence, so a note can never become another
  run's evidence (the commit then passes on the check alone and writes none).
- **A request can never carry a fence.** Only `lakana_worker.pipeline._run_one` builds one;
  `test_no_run_context_on_the_wire.py` forbids `writefence` and `workerid` in any request and
  `WriteFence` in the server's sources.
- **The refusal's journey:** `task_outcome.classify` gives TRANSIENT for it (a SQL task is retried),
  `failure_cause` gives `worker_lost`, and `_keep_a_prior_stamp` leaves the status the ender wrote.

### The sweep of lost query runs (M5c3b)

The leading scheduler, on every tick (`store.scheduler_tick(..., lease_seconds)`, also when no
task has a transition), ends each `RUNNING` query run that no alive worker holds
(`workers.without_alive_worker`: the worker's heartbeat is a lease old or its row is gone; a run
without a worker id, claimed by a release that wrote none, once it started a lease ago, by the
database's clock). A wrong sweep fails a healthy query or tells a user to repeat a write that
landed, so:

- **One conditional `UPDATE` decides.** `SKIP LOCKED` only chooses candidates. The statement that
  ends a run carries `status = 'RUNNING'`, the evidence as it was read (`rows_written IS NULL`
  for `FAILED`, `IS NOT NULL` for `SUCCEEDED`) and "still no alive worker"; `rowcount` is
  checked, and a run that changed in between is left for the next tick. The ORM object is never
  the decision. The statement sets status, message, cause and `finished_at` only, never
  `rows_written`, `snapshot_id` or `target_table_id`.
- **The evidence is `rows_written IS NOT NULL`, `0` included** (an empty append, a view, an empty
  create), and nothing else: not `snapshot_id`, not `target_table_id` (set at submission). One
  predicate (`store.has_committed`, as SQL `store.committed_write`) is shared by the sweep, the
  cancel of a lost run, the memory stop and the task path. A committed write ends `SUCCEEDED` with no message
  (a user who runs it again would append twice); its run has no `watermark`, `schema_diff` or
  lineage summary, because only the worker computes them.
- **Every ender, in one place.** (1) The sweep, on the leader's tick, for a run no alive worker
  holds. (2) The idle worker (`store.end_orphaned_runs`, from `poller.poll_forever`) for runs that
  still carry its own id although it runs nothing: right after each item it ran and at most every
  5 s while idle, with the same statement and rule. It ends `RUNNING` deploy runs under its own id
  too, `FAILED` with `DEPLOY_LOST_MESSAGE` and no event, by the sweep's one statement
  (`store._end_deploy_where`) with `worker_id` as the condition; true because a deploy finishes
  in one transaction (`DeployService._hold` then `_finish`), so a failed final write published
  nothing. A deploy in flight is never ended: it runs inline in `poll_forever`'s own thread (the
  queries served beside a Python task are `only_queries`), and the ender runs only between items. (3) The task path (`store._apply_task`) for
  every `RUNNING` run of a task whose lease is lost: `SUCCEEDED` for one with the evidence, and
  the task with it, **except a task that awaits its checks** (`store.awaiting_checks`: the
  asset has checks, the task is not ended, and it is stamped *written* or its current write run
  shows the evidence): that task goes back to `pending`, uncounted, its attempt `lost`, its stamp
  kept, and every other reclaim statement requires that it does not await checks, so a write that
  lands between the snapshot and the statement turns a stale reclaim into a miss. A count of a
  check is a task's own `RUNNING` query run that is not its write, has no target and is not
  bound as the task's `query_run_id` (`store.is_check_count`): the
  sweep and the task path end it `FAILED` with `CHECK_LOST_MESSAGE`, never `SUCCEEDED`. (4) The memory stop, and (5) the cancel of a
  lost run, which share the predicate `committed_write`. After a gap in its own ticks (more than
  half the lease beyond the scheduler interval, or a new leader) the leader pauses ender (1), for
  queries and deploys, until `renew_seconds + 5 s` of database time have passed, so that healthy
  workers can beat first; ender (3) is not paused. An interval of half the lease or more is not
  a gap, or the sweep would never run.
- **The role of a leader that vanished.** The scheduler role is a PostgreSQL session
  advisory lock; a leader that disappears without closing its connection (power loss, a cut
  network on another machine than the database's, a paused VM) holds it until the server drops the
  backend, which with default TCP settings takes about two hours. `lakana_core.db.create_engine`
  therefore sets, on **every** connection of an engine whose dialect is PostgreSQL (the role's
  dedicated connection and all others, so a dead worker's row locks go too), `SET
  tcp_keepalives_idle`, `tcp_keepalives_interval`, `tcp_keepalives_count` and `tcp_user_timeout`
  (not as pg8000 `startup_params`: a startup parameter the server does not know, such as
  `tcp_user_timeout` before PostgreSQL 12, is fatal for the connection, while a refused `SET` is
  not; pg8000's `tcp_keepalive` flag is the other direction, the client probing the server), from
  the lease: idle `lease // 3`, interval `lease // 6`, two
  probes, user timeout `idle + 2 * interval` in milliseconds (20 s, 10 s, 2, 40 s with the default
  lease). A dead client is **expected to** be noticed by the server within about 40 s, on
  platforms and PostgreSQL versions that honour the settings (not on a unix socket). **Tested:** the
  values reach the server session (`pg_settings` on the role's connection and on a pooled one,
  `test_run_engine_integration.py`), and the unit tests for the derivation, the dialect gate and the
  failure path. **Not tested:** that a cut network frees the role; that needs the kernel to drop a
  connection, which one host and one container network do not produce deterministically. A server
  that refuses a setting costs one logged warning per engine and never the connection; each setting is
  issued and committed alone, so one refusal does not undo the others. No setting turns it off.
  SQLite frees the role by its heartbeat (10 s) and is not concerned. The other direction (the
  client noticing a dead server) is `pool_pre_ping`, unchanged.
  **Where the settings do nothing, without a warning:** through a connection pooler the probes
  test the pooler, not the worker (workers and server must connect to PostgreSQL directly; a
  pooler in transaction mode also breaks the role itself, a session lock); on a PostgreSQL host
  that is not Linux `tcp_user_timeout` has no effect and the keepalive settings alone decide; on a
  unix socket they do nothing, harmless as both ends share a machine. PostgreSQL before 12
  refuses `tcp_user_timeout` (that one does warn). **One live client can be cut:** one frozen
  for longer than the user timeout while a result larger than the socket buffers is in transit
  (the peer's window stays zero). **After a server-side cut** pg8000 raises a raw
  `ConnectionResetError` on the next call (not a `DBAPIError`, not caught by `pool_pre_ping`);
  `PostgresAdvisoryLock.acquire` treats it like a database error (drops the connection, not
  leader, one INFO line); other call sites are not changed and see the raw error once.
- **The claim holds a `RUNNING` run to its claimer.** `run_one`'s start `UPDATE` matches a
  `QUEUED` run, or a `RUNNING` one whose `worker_id` is this worker's (a SQL task's write run is
  inserted `RUNNING` under its worker's id). A claim that matches nothing executes and writes
  nothing. On PostgreSQL the dequeue's row lock already did this; on SQLite two workers can
  both pick a `QUEUED` row, and the loser's claim now finds it `RUNNING` under the winner.
  A final update refused while the stored run is still `RUNNING` (under another id) writes no
  `QUERY_COMPLETED`: the worker that holds it writes the one event.
- **Which statement ends which run.** A SQL task's own write (`task_run_id` set, `task_token_id`
  null) is the task path's: `store._apply_task` ends it when the task's lease is lost. While its
  task run is `RUNNING`, the write is the task's current one (`task_runs.query_run_id`) and
  `lease_expires_at >= now` (the database's clock) the sweep and the idle worker do not touch it,
  in the candidate read and in the ending `UPDATE`: the heartbeat and the lease are two threads
  with separate phases, and ending a write under a live lease made the task fail for good with
  its rows in the table. `cancel_query` already refuses a task's write and points to
  `lakana runs cancel`, so the cancel path needs no such condition. Once the lease is not live,
  the sweep and the idle worker end the write by the evidence rule like any other: `SUCCEEDED`
  with `rows_written`, otherwise the lease message and cause `worker_lost`; neither writes a
  `QUERY_COMPLETED` for it (the task's own worker does, if it is alive). Every other `RUNNING` run
  without an alive worker (an ad-hoc query, a Python task's input query, maintenance) is the
  sweep's. Both statements require `RUNNING`, so a run is ended once.
- **A task whose write committed is not run again.** (Not for a task whose asset has
  checks and whose write is in the table: that task is *unchecked* until a worker records its
  verdict, and none of the rules below ends it as `succeeded` or `failed`; see "Checks and the
  rollback (M5d-a)", "Every ender" for the rule.) When the lease of a `RUNNING` task is
  lost and its **current** write run shows the evidence (`TaskSnapshot.committed`, read in the
  snapshot's task query by an outer join on `task_runs.query_run_id`; `_take` clears the link at
  each claim, so an earlier attempt's run never counts), `tick` emits `SUCCEEDED` with `lost`
  instead of `PENDING`, `FAILED` or `CANCELLED`: the evidence wins over a cancel request and over
  "last attempt". `_apply_task` first locks the task's row (`SELECT ... FOR UPDATE`, a statement
  of its own) and then runs the statements, each with the evidence in its `WHERE`: `EXISTS` for the
  success, `NOT EXISTS` for every other reclaim. The lock comes first because a write holds the
  task's row `FOR SHARE` from its fence to its commit: a single `UPDATE` that waited for that lock
  would judge the evidence by the snapshot it took before the wait (Postgres re-checks the quals
  of a waited-for row only when the row changed), and could put back a task whose write had just
  landed (proved by `test_a_commit_that_lands_while_the_reclaim_waits_for_the_task_stops_the_retry`).
  The task (`succeeded`, `error_message` = `COMMITTED_BEFORE_LOST_MESSAGE`), its open attempt
  (`succeeded`, `rows_written` from the evidence, the same message) and every `RUNNING` run of
  the task with the evidence (`SUCCEEDED`; the rest `FAILED` with the lease message) end in one
  transaction, and downstream tasks proceed in the same tick. The worker never recorded the
  watermark, schema diff or lineage summary of such a task: they stay empty, not invented; its
  `finished_at` is the tick's time, so its duration includes the wait for the lease. The memory stop does the same through `record_attempt(on_committed=...)` (the
  attempt ends `succeeded` instead of `failed`/`timed_out`, not retried). So does the worker's
  own recording (`tasks._finish` passes `on_committed` for every outcome): a task whose current
  write run shows the evidence is recorded `succeeded` also when a stamp failure, a drain
  release, a cancel or a failure would have retried, released, cancelled or failed it. (For a task
  that awaits its checks, `record_attempt` ignores `on_committed` and puts the task back instead:
  see "Checks and the rollback (M5d-a)".) `tasks._close_write` ends a run with the evidence `SUCCEEDED` (two statements, the evidence in
  each `WHERE`), and `pipeline._keep_a_prior_stamp` lands a failure or cancel outcome of a run
  that has the evidence as `SUCCEEDED` (one conditional `UPDATE ... RETURNING`), clears its
  error fields and audits one `QUERY_COMPLETED` with that status. A worker that is alive
  after all and records its own outcome at the same moment races on the task's row lock in
  `record_attempt`: one of the two wins, the task ends `succeeded` once and no second attempt
  exists. An incremental write was never at risk unless its key is `NULL` in every row: the next
  run reads `max(key)` from the table itself (`read_watermark`) and writes only rows above it.
- **Passed by, not waited for.** Candidates are read `FOR NO KEY UPDATE SKIP LOCKED`: a run is
  skipped while another transaction holds it with a conflicting lock, in practice the write
  fence's `UPDATE` between the fence and the commit (microseconds, no I/O), and is seen on a later
  tick. The scheduler never waits for a row lock. The mode is not `FOR UPDATE` because the
  lineage edge's foreign key holds `FOR KEY SHARE` on the run's row during a write's metadata
  upload: a worker stopped there (SIGSTOP keeps its connection) would keep its run `RUNNING`
  until it woke. `FOR KEY SHARE` does not conflict with `FOR NO KEY UPDATE` nor with the
  `UPDATE` that ends the run; the sweep ends it, and the woken worker's fence meets a run that
  is no longer `RUNNING`. Proved on Postgres by
  `test_lost_workers_integration.py::test_a_write_held_before_its_commit_is_ended_and_then_changes_nothing`,
  which also asserts that the held worker has the key-share lock; do not change the lock mode
  without that test.
- **At most one completion event per run,** written by whoever ended it (`QUERY_COMPLETED`: the
  sweep, a cancel of a lost run, or the worker). Four exceptions have none: the memory stop (it
  records the failure and writes no event, as before); a run whose submitter was deleted; a
  Python task's input query that the task path ended because its worker is dead (that worker
  cannot write one); and a SQL task's own write ended by the sweep, the idle worker or the task
  path because its worker is dead, or by a live worker's own clean-up after its final update
  failed. A
  late worker whose final update is refused
  (`pipeline._keep_a_prior_stamp` returns `False`, and it holds to the worker id as well as the
  status) writes none when the sweep or a lost-run cancel ended the run; after a task's lease
  reclaim, which writes none, the worker's event stands.
- **A living worker counted lost** (after a suspend, or because its own view of its heartbeat is
  younger than the database's) has a seconds-old run ended. When it wakes, its status update, its
  commit (the write fence) and its completion event are all refused: one final status, one event.
- **The cancel and the memory stop use the same rule.** A cancel of a run no alive worker holds
  ends it at once: `CANCELLED` without evidence, `SUCCEEDED` with it (never `CANCELLED` over a
  committed write); an alive worker is asked to stop, as before. `record_memory_failure` runs two
  statements, `SUCCEEDED` for a run with evidence that is neither maintenance nor a SQL task's own
  write and `FAILED` `out_of_memory` for the rest, each with the evidence in its own `WHERE`; a
  commit between them leaves the run `RUNNING` for the sweep.
- **Passed-by rows.** The sweep does not touch `QUEUED` runs (the predicate has no status filter;
  the caller adds it) or runs of an alive worker.
- Tests: `test_runs_store.py` (the sweep, the two orders against a late heartbeat and late
  evidence, the task lease, the idle worker's orphans), `test_query_service.py` (the cancel),
  `test_pipeline_outcome.py` (the late worker, the memory stop, the orphan), `test_poller.py`,
  `test_scheduler.py` (the guard after a gap), `test_main.py`.

### Deploy runs (M5c3b)

The same sweep ends a `RUNNING` deploy run (deploy, dry run or rollback) no alive worker holds
(`store._end_deploy_run`, one conditional `UPDATE` on status and "no alive worker"; `FAILED` with
`DEPLOY_LOST_MESSAGE`, no audit event, as `DeployService.fail` writes none; candidates `FOR NO
KEY UPDATE SKIP LOCKED`, and no foreign key points at `deploy_runs`). The other half is the
check at the four finishing points of `DeployService` (`record_deploy`, `record_dry_run`,
`execute_rollback`, `fail`): `_hold` locks the run's row (`SELECT … FOR UPDATE`; on SQLite a
write that changes nothing comes first, because `sqlite3` begins a transaction at the first write
and a bare `SELECT` would leave a gap) and refuses with `DEPLOY_ENDED_MESSAGE` unless the run is
`running` under the caller's worker id, in the same transaction as the pointer swap, the
project version, the status and the audit event. Consequences to keep:

- **No evidence rule for deploys.** The finish is one transaction, so a deploy either committed
  (its run is no longer `RUNNING`; the sweep's `UPDATE` matches nothing) or changed nothing
  visible. Files in the object store (the code archive) are written before the transaction and
  are orphans if it never happens; `sweep_code_archives` removes one only when no project version
  names it, it is over `ORPHAN_BLOB_GRACE` old and no deploy is queued or running on its storage root.
- **`_hold` comes first.** Moving the check after the writes would not work: the `SELECT`
  autoflushes the caller's own `status = SUCCEEDED` and reads it back. The unique-violation branch
  of `record_deploy` rolls back, which releases the lock, and calls `_hold` again.
- **`fail` accepts a `QUEUED` run** (nobody has claimed it; an inactive principal is failed
  before a worker takes the run), but never overwrites an ended one.
- **A stale worker does not stop a running deploy.** Only the sweep and the check at the finish
  end a lost deploy.
- Tests: `test_projects_deploys.py` and `test_deploy_hold_sqlite.py` (the finishing points and the
  hold, on both databases, including a late rollback that would move the pointer back),
  `test_runs_store.py` (the deploy sweep), the worker's `test_deploy.py` (a worker that wakes
  late) and `test_lost_workers_integration.py` (both orders of sweep and hold on Postgres).

## Run execution (M5c1)

- **Code integrity:** before the first task of a run on a worker it reads `code_uri` (which must
  lie under the environment's storage root) and compares its SHA-256 with `code_sha256`; a
  mismatch, a missing object or an escaping path fails the task permanently, flags the run for
  cancellation and records `CODE_INTEGRITY_FAILED`. A storage error is retried.
- **Run principal at execution:** the worker re-reads the run principal; a deactivated or deleted
  one fails the task (and `run_one` refuses an inactive principal again, closing the window
  between the check and the query). In the check phase of a task whose table was built, a
  principal that is deactivated (its row exists) makes every check `errored`
  (`ERROR_NO_PRINCIPAL`) and the table is rolled back; a principal whose row no longer exists,
  or a run without one, cannot start the phase (see "What is not defended" under the checks). A
  `source_check` task fails like a build in both cases. The write run is bound as the task's `query_run_id` before
  any namespace is created, so only the current attempt carries a usable run context.
- **Leases:** a worker renews and records an outcome only while it still owns the lease and the
  claim (`task_runs.claim_count`, which only grows — the attempt number repeats after an uncounted
  retry; `renew_lease`'s and `record_attempt`'s condition, and the scheduler's reclaim), so a reclaimed task is never finished twice; the renewal thread
  is stopped before the outcome is recorded. Timeouts, a lost worker and storage/network errors
  are retried; validation errors, permission refusals and integrity failures never are.
- **Failure text:** failures are classified by exception type only. `run_one`'s returned
  exception is unredacted and can carry storage locations; only the stored, redacted
  `QueryRun.error_message` reaches `task_runs`, `task_attempts` and the log. For a check not
  even that reaches a `CheckResult`: see "Checks and the rollback (M5d-a)", "What a result may
  hold".
  A refusal is re-checked against `runs.cancel_requested` (the protected-write guard refuses the
  instant it is set, before the lease keeper sees it): a cancelled run's task ends `cancelled`, not
  permanently failed. A claim that only sets the table back is not stopped by the request
  (`cancel_kind` returns nothing for it).

## Python tasks and bound task tokens (M5c2a)

User documentation: `docs/site/how-to/projects.md`, "Python assets". This section is what a reviewer of
code in this area has to know.

- **Deploy never runs repository code.** `lakana_core.projects.python_assets` reads a `.py`
  asset with `ast`; `lakana_core.projects.lockfile` parses `pyproject.toml` and `uv.lock` as
  TOML. Nothing is imported, resolved or installed at deploy. Discovery refuses every decorator
  but the single `@asset(...)`, so a file that deploys is a file the harness selects the same
  function from.
- **A Python task is an SDK client** (rule 2). `lakana.runner` lives in the SDK and imports
  nothing of core, server or worker (import-linter's `sdk-is-independent`). It reads through
  the query API and writes through the Arrow replace route with `expected_snapshot_id`; an
  artifact asset (M5c2b) reads and writes through `client.artifacts` instead. It is
  started as `<venv>/bin/python -P -m lakana.runner`; it imports what it needs first, then
  *appends* the repository root and `src/` to `sys.path`, so a repository file cannot shadow
  the standard library or an installed package.
- **Bound tokens.** The worker mints one token per attempt (`TaskTokenService.mint_for_task`,
  no `MINT_TASK_TOKEN` check: the worker is the platform), bound to `(task_run_id, claim)`.
  `resolve_task_token_scope` accepts it only while that task run is `running` with that
  `claim_count` and its run is `running` and not cancel-requested, so a reclaimed, finished,
  cancelled or superseded attempt's token is dead at once. The worker also revokes it on every
  path out of the attempt. No REST schema accepts `task_run_id` or `claim`; the 0016
  downgrade deletes bound tokens. Scope rules: see "The authorization seam" (`BOUND_TASK_TOKEN_ACTIONS`,
  `_check_bound_scope`) and the lockdown section (the claim-form `RunContext`).
- **The token's path.** Minted in the worker, written to the child's stdin, held in the child's
  memory. Never on a command line, never in the environment, redacted from the task log
  (the whole token and its secret part, including across a flush boundary) and from the result
  record's message.
- **`LocalProcessRunner` is not a sandbox, and one instance is one trust domain.** The task
  runs as the worker's operating-system user. It can read what the worker can read (the
  worker's own configuration and credentials, its home directory, the network the worker
  reaches) and it can write the shared venv cache, so one task can poison the environment of
  another task, of another project, or of another client's task, that has the same lock and `pyproject.toml`
  (the venv key covers both). The
  scrubbed environment (`PATH`, `HOME`, `TMPDIR`, `PYTHONUNBUFFERED`, `PYTHONDONTWRITEBYTECODE`,
  `POLARS_OOC_SPILL_DIR` and, when the worker has a memory limit, `POLARS_OVERRIDE_TOTAL_MEMORY_MB`
  and `POLARS_OOC_DISK_BUDGET_MB`: a directory and sizes, no secret),
  the private per-attempt directory and the process group the supervisor kills are hygiene.
  What bounds a task is its token. Therefore everyone who may deploy Python code to an
  instance is trusted with everything its worker can read; run one instance per client. Never
  describe this runner as isolation in code, docs or messages. Local mode and
  `LAKANA_RUN__RUNNER=local` keep this, and the trust domain includes holders of
  `MANAGE_CONNECTION` there: a connection test dials from the worker's host (any address the
  connection names; paths under the ingestion roots), a probe a data engineer without `DEPLOY`
  did not have before. A `DockerRunner` worker runs a test through the launcher's `check` op
  instead (see "Task egress: connections, the proxy and the relay (M6)"): the task image, the
  task's network rules for that one connection, so it reaches only what such a task could.
- **`DockerRunner` isolates projects, not hostile code.** Each task runs in a container that the
  launcher (`lakana_worker.launcher`) starts with fixed fields (`requests.run_container_spec`,
  `_host_config`): uid 10001 in group 10003 (`TASK_USER`; builds run as 10002:10002, so a task
  cannot change its environment), `CapDrop: ALL`, not privileged, a read-only root filesystem,
  code and environment read-only (`/code`, `/env`), a private `/work` (a work-volume subpath) and
  a `/tmp` tmpfs (`noexec,nosuid,nodev`, 64 MiB), memory (no swap), CPU and pids limits, an init
  process, private IPC and cgroup namespaces, no log driver, `no-new-privileges` where Docker
  allows it (off on snap Docker, detected by a probe at start), and a network of its own
  (internal, no IPv6, `gateway_mode_ipv4/6=isolated`) shared with the `server` service only,
  plus the `egress` service and the task's relay when its asset declares connections (see "Task
  egress: connections, the proxy and the relay (M6)" below). The token is on stdin only. A task reaches every port the server's container listens on, and
  the REST API with its own token, as before. Containers share the kernel. `Runner.isolated` is
  true for this runner only; `PythonRuntime` refuses a mismatch of runner and environments, and
  `_prepare` refuses a protected environment's task when the runtime is not isolated (read once
  per attempt, when it is prepared: an attempt already past `_prepare` when the environment is
  protected runs to its end).
- **The environment build runs code too.** A package built from source (an sdist) runs its PEP 517 backend as the worker's user, with network access, and sees the
  index and proxy credentials passed to the build. The worker runs `uv sync --frozen --no-config`: the project's `[tool.uv]` settings and
  any `uv.toml` (a system-level one on the worker's host too) are not read at build time (a
  project's `https-proxy` or `allow-insecure-host` would otherwise send an index credential to a
  host the project chooses; pinned against the real uv in `test_index_credentials.py`). They shape
  the lock on the author's machine only. Still read: the lock, and the index definitions in
  `[[tool.uv.index]]` (a credential in such a URL goes to that index's own host only). A root
  `uv.toml` is still refused at deploy and by the worker. The lock decides what is fetched, and the
  rule names indexes, not download hosts: each package's `source.registry` must be PyPI, the
  project's `wheelhouse` folder, the operator's `LAKANA_RUN__INDEX_URL` or a registered package
  index, and another index, a git source and a direct URL are refused at deploy and before every
  execution (`lockfile_issues`, `source_issues`). A wheel's or sdist's own URL in the lock is
  checked only for its scheme (#77): an index's file must be an absolute `http`/`https` URL (no
  `file:`, no path) with a `sha256`/`sha384`/`sha512` hash, and a `wheelhouse` package's file must
  be a `path` inside the folder (no `url`); `wheelhouse` files carry no hash, since `uv lock`
  writes none for a folder. The host is not checked, by decision (#77): the strong hash pins the
  bytes, so another host cannot change what is installed, and which hosts a build may reach is a
  question for the egress rules of task isolation, not for the lock check. uv downloads from that
  host, and no credential is sent there (a credential is bound to its index's scheme, host and
  port). A URL the strict
  `comparable_index_url` rule refuses is not a registered index; the operator's index has its own
  lenient comparison (`KnownSources.is_known`). Local path and workspace dependencies are refused at deploy
  (`lockfile_issues`) and again before the build. Detached child processes of user code are not
  killed (no cgroup). The uv cache is trimmed above `LAKANA_WORKER__PACKAGE_CACHE_MAX_BYTES`
  (`lakana_worker.caches`, #206): the worker deletes nothing itself, it runs `uv cache prune` and
  `uv cache clean <names>` (fixed argv, no shell, offline, `--no-config`) and ends a command at once
  when uv says another process holds the cache's lock, so a build of another worker on the shared
  volume is never interrupted; no trim starts while this worker builds (`builds_in_progress`). A
  package name comes from the cache's own directories, which a task under `LocalProcessRunner` can
  write (one trust domain), so it is passed only when it matches the normalised-name pattern (never
  a leading `-`). Environments hold hard links or copies of the cache's files, never symbolic links,
  so removing an entry never breaks a running task's environment. `GET
  /api/v1/environments/{name}/usage` reads only the catalog database (sizes measured by the
  leader's sweep from one metadata file per table, at most 200 per sweep), so it cannot make the
  server walk a bucket; it needs `MANAGE_ENVIRONMENT` on the environment because the totals cover
  tables and tombstones the caller may not see. The attempt
  sweep deletes only old, unheld direct children of the private `attempts/` directory with the
  worker's attempt-name pattern, via `remove_private_tree`; a link or foreign name is left alone. The venv cache directory must be owned
  by the worker's user, mode 0700 and not a symlink (`VenvCacheUnsafe`, a permanent failure).
- **Untrusted inputs of the worker:** the code tarball (digest re-checked, unpacked fresh for
  every attempt with no links and no special files into a read-only directory inside the
  private attempt directory), the result file the child writes (opened `O_NOFOLLOW`, regular
  files only, 64 KiB, shape-checked, and never believed: success needs the worker to find this
  attempt's own write, #49: a snapshot on the current branch, newer than the attempt's start,
  whose summary carries `lakana.task-run-id` and `lakana.task-claim`; `CatalogService.commit_table`
  and `_write_new_table` set both from the claim-form `RunContext` only and remove every
  `lakana.*` entry a client put in an added snapshot's summary, so no client, Iceberg REST included, can claim an attempt's write (a SQL
  task's write run, the query-run form, gets `lakana.task-run-id` alone, which never proves an
  attempt: `written_by_attempt` wants both); a table
  created without rows is proven by its location's `holder_run_id`, and only the current claim of a
  task run can commit, `record_pending`), the child's output (redacted, control characters replaced, 1 MiB per
  attempt in all), uv's output (redacted of proxy and index credentials).
- **The artifact harness works by directory descriptor (#67):** the scan and the upload run below
  the descriptor `lakana._artifact_harness.pin` returns (`client.artifacts.upload(..., dir_fd=...)`), and each input is
  downloaded below the descriptor `make_workspace` holds on `inputs` (`download(..., dir_fd=...)`);
  the process's working directory is never changed or used. Details under "The artifact store
  (M5c2b)", "Residuals of the harness".
- **Review checklist for changes here:** a new exit path must still revoke the token, release
  the venv lease and remove the attempt directory; a new action for bound tokens must be added
  to `BOUND_TASK_TOKEN_ACTIONS` *and* handled in `_check_bound_scope`; nothing may put the
  token into `argv`, the environment, a log line or an exception message; user code must never
  be able to choose its own failure classification (the `conflict` flag is set only by the
  harness's upload path).

**Artifacts and bound tokens (M5c2b).** An artifact is a row of the same name registry as a
table, so the same two rules cover it: a bound token reads only declared inputs (`READ_TABLE`) and
writes only its own asset (`CREATE_TABLE`, `WRITE_TABLE`), never `DROP_TABLE`.
`BoundTask.output` and `BoundTask.keep_versions` come from the project version manifest, read through
`entry_output` and `entry_keep_versions` as untrusted input (a wrong type, case or range reads as
`table` and as "keep all"). The lockdown has three operations for artifacts:
`WriteOperation.ARTIFACT_VERSION` is materialising, so a task may do it to its own asset;
`DELETE_ARTIFACT_VERSION` and `DROP_ARTIFACT` are not, so a bound task token never may, and in a
protected environment they need a break-glass reason from a holder of `MANAGE_ENVIRONMENT`. The
guard also enforces the output kind, for a run context of either form, on the task's own asset:
it reads the task's manifest entry in the run's project version (`python_entry`, then `entry_output`;
a missing or malformed entry counts as `table`), so a task that produces a table is refused
`ARTIFACT_VERSION` ("Task '<asset>' produces a table; it cannot add an artifact version. To
store an artifact, declare the asset with output=\"artifact\".") and a task that produces an
artifact is refused every table write ("Task '<asset>' produces an artifact; it cannot write a
table. Write the artifact's files into lakana.output_dir() instead."), at `check` and again under
lock at `record_pending`. The worker's in-process (query-run) form never adds a version on its own
asset, whatever the entry says: a version arrives over REST with the bound token. The refusals
are audited as `PROTECTED_WRITE_DENIED` with `reason: output_kind`.

**Reading an artifact.** Every read route authorizes `READ_TABLE` on the name
before it looks anything up, so a caller without the privilege gets one 403, with one text,
whether or not the artifact, the version or the file exists; the list shows only artifacts the
caller may read (an empty list, never an error, for a namespace they cannot see). A task token
(bound or not) gets a version without `task_run_id`, `run_id` and `project_version_id`;
`commit_sha`, `created_by` and `deleted_by` stay. A download is audited by the service, once per principal, token and
version per upload lifetime, before the first byte is sent, so a download that later fails is
audited too; a bound token writes none. The body is streamed with the manifest's size as
`Content-Length`, no database transaction open, a deadline of 60 s plus the size at 64 KiB/s (the
server ends a download slower than that), no slot of the append limiter and a slot of its own
(at most 32 files at once per process; one more is a 503 with `Retry-After: 1`, which the SDK
asks again); an object whose length is not the manifest's, or a storage failure after
the first byte, ends the response unfinished (the connection is cut and the client sees an
incomplete body). The SDK treats the manifest it receives as hostile: it validates every path
with its own copy of the rules (a part is at most 255 bytes), writes into a staging
directory without following a link and moves the finished tree to the target only when every
file matches its size and SHA-256; an existing empty target is never replaced. A
person's copy is private (files 0600, directories 0700, less the umask) because the contents are
access-controlled on the server; `read_only=True` seals it (0400/0500) for a task's inputs
.

## DockerRunner: the launcher client and environments (M7b, #38)

- **The worker talks to the launcher only through `lakana_worker.launcher_client`.** One request
  per connection, the launcher's token read (bounded, ASCII) from the file next to the socket and
  added to every request. Every answer is untrusted input: anything outside the protocol (not
  JSON, nested too deeply, a log that is not base64, a line over 1 MiB) is "runner unavailable",
  never another exception. A refusal (`LauncherRefused`) is permanent; an unreachable launcher or
  a Docker failure (`LauncherUnavailable`) is transient and names the `launcher` service and
  `LAKANA_RUN__LAUNCHER_SOCKET`; a log sink that raises (`LogSinkFailed`) stops the container.
- **`DockerRunner` sends the task description on the container's stdin and nowhere else**: the
  token never appears in another request field, the environment or a command line. The
  description is the local one with the container's paths (`/work/result.json`, `/work`) and no
  parent pid. The container's output is redacted like a local task's, a token split across
  Docker frames or log lines included; the result record in `<attempt>/task` is read with the
  same distrust (`O_NOFOLLOW`, regular file, bounded) and a stale one is removed before the run.
  Docker's `OOMKilled` sets the memory stop reason, and so does exit 137 (SIGKILL) on a run the
  launcher neither timed out nor stopped: the flag comes from a containerd event that is lost
  when the container goes first. A cancel set first wins.
- **A stop is asked for until the launcher confirms it, and the worker does not wait forever.**
  The launcher's `stop` answers `stopped: true` only when Docker stopped the container, found it
  not running or gone, or the run has no container yet; a failed or refused Docker call is
  logged and answered `false`. `DockerRunner` asks again on `false` (also before the launcher
  registered the run): the first retry at the next poll, then a gap that doubles up to 5 s
  (`runners.stop_retry_gap`). Its launcher call has a deadline of the task's timeout, the kill
  grace and `runners.DEADLINE_MARGIN_SECONDS` (900 s: the launcher's image pull and wait
  margin); past it the client closes the connection (`LauncherTimedOut`), which makes the
  launcher kill and remove the container, and the task fails as timed out naming the launcher.
- **A build stops with its task (#291).** The supervisor's `KeeperStop` reaches the build as
  `stop`: `DockerEnvironments.acquire` asks the launcher to stop the build by id and owner, with
  the same retries as a run, and once the launcher confirmed it waits at most `stop_wait` (30 s,
  for an image pull the launcher cannot interrupt) before the task ends without the result; the
  launcher kills the build container (grace 0), removes the private cache and the environment
  volume and marks nothing complete. A build queued behind another build of its environment
  stops waiting (`_LOCK_POLL`). The local runner's `venvs.acquire` polls `stop` with the size
  watch, kills uv's process group, removes the build directory and publishes nothing; a wait for
  another task's build lock ends too. `VenvBuildStopped` is classified by the keeper
  (`_refuse_if_stopped`): cancelled, released or lease lost, never a build failure.
- **An environment belongs to one project.** Its key (`docker_environments.environment_key`) is
  the SHA-256 of the project's id, the lock digest, `pyproject.toml`'s digest, the Python version
  and the credential-free index set; the launcher adds the image to the volume's name. The
  project is in it because a lock pins every index package by hash but not the files of a path
  source or a vendored package in the repository: without it, a project could commit another
  project's exact `uv.lock` and `pyproject.toml` beside its own copy of a vendored package, and
  the other project's tasks would run that code with their own token (PR 2 security review, I4).
  The cost is one build per project for a lock several projects share. Within one project, a
  vendored package changed without a change to `uv.lock` or `pyproject.toml` still reuses the
  built environment, as the local venv cache does.
  The project id the worker passes is `python_tasks.environment_owner(repository_id,
  environment_id)`, a UUIDv5 of the repository and the environment, never a name: one
  repository deployed to dev and prod gets two environments, so a dev deployer who changes a
  vendored package without changing the lock cannot hand that code to prod's tasks and prod's
  token. A project deleted and registered again gets a new repository id and a new key.
- **The worker's start with `LAKANA_RUN__RUNNER=docker`** (`__main__._python_runtime`): one
  `LauncherClient` on `LAKANA_RUN__LAUNCHER_SOCKET` serves `DockerRunner` and
  `DockerEnvironments`, both owned by `launcher_client.claim_owner`: the host name and a random
  token kept in `launcher-owner` in the worker's cache directory, locked (`flock`) for as long as
  the worker runs. A second live worker on the same directory takes `launcher-owner.1` and so
  on, so two workers that share a host name never share an owner: the `cleanup` one asks for at
  its start removes only what an earlier process of the same worker left, never the other's
  running tasks. Without a writable directory the token is random and nothing is kept (the
  launcher's deadline label still removes leftovers). The worker asks the launcher once at
  start to remove what its earlier process left (`cleanup`), and starts anyway if the launcher
  cannot be reached. The attempt directory is
  `tempfile.mkdtemp(prefix="attempt-")` directly under the work directory, which must be the
  mount of the launcher's work volume: the launcher mounts `<attempt>/code` and `<attempt>/task`
  by name (`requests._ATTEMPT` accepts mkdtemp's names; a test pins the agreement). The local
  runner refuses a project whose `python:` names another Python than the worker's own
  (`no_runtime`). `LAKANA_RUN__HTTPS_PROXY` is refused at start with the docker runner (the
  egress proxy is the way out; a company proxy is `LAKANA_EGRESS__UPSTREAM_PROXY`).
- **The trust mount** (#292). With `LAKANA_RUN__CA_BUNDLE` the worker builds the trust bundle
  once at start, in memory (`lakana_worker.trust.build_trust_bundle`): Mozilla's roots (certifi)
  plus only the `CERTIFICATE` blocks of the operator's file, each parsed as X.509 and written
  again canonically, so anything else pasted into the file never reaches a container. The file
  is read once (`O_NONBLOCK`, regular file, at most 1 MiB): judging and copying the same bytes
  leaves no check-to-copy swap. A file with a private key (PEM or PGP), without a certificate,
  with a damaged one or with a `TRUSTED CERTIFICATE` block stops the worker, because every task
  can read the bundle. The worker, not the launcher, writes the bytes into each attempt's
  `trust/trust.pem` (`install_trust`: a file, never a link; a planted link at `trust` is
  refused, one at `trust.pem` replaced without being followed), and the run or build request
  carries only `trust: true`; the launcher mounts `<attempt>/trust` read-only at `/trust` and
  sets `SSL_CERT_FILE` and `LAKANA_CA_BUNDLE`. Read-only because a task owns its attempt's
  files: only the mount stops it from rewriting what a later build of the same attempt trusts
  (`test_docker_trust_integration.py` proves `EROFS`). Under the docker runner nothing is
  written to the worker's cache, so replicas sharing it never read each other's bundle; the
  local runner writes `trust-<sha256[:16]>.pem` there, named by its content, never deleted.
- **A build gets only what its lock needs**: the credentials of the registered indexes it uses
  (an index without a credential is a host to reach, not an entry of `UV_INDEX`), the operator's
  index, and the `host:port` of each of those indexes for the egress proxy. Credentials are decrypted only when
  a build runs, never for an environment the launcher reports complete; the build's output is
  redacted for every form of every credential before it reaches the task log.
- **A build's only way out is the egress proxy** (`launcher/egress.py`, `lakana-egress`,
  standard library; Squid and tinyproxy are GPL). The launcher attaches the `egress` service to
  each build network and puts a token in the build's `HTTPS_PROXY` (`egress_token.mint`):
  HMAC-SHA256 with `egress.key` (32 random bytes, hex, mode 0640, in the `egress-key` volume the
  proxy mounts read-only) over a purpose (`build`), the build network's /29, exact host:port
  pairs (`requests.build_targets`: exactly the request's `targets`, the `host:port` of every index
  the build may use, with a credential or without, from `docker_environments.build_targets`;
  parsing refuses a credential or an operator index whose pair is not among them; #301) and an
  expiry (the build's timeout and a minute, counted after the image pull). The proxy keeps no
  state and knows nothing of builds: it tunnels `CONNECT host:port` only when the token
  verifies, the client's address is in the token's network (a token copied into another
  container is refused), and the pair is in the token; host matching is exact on one spelling
  (lower case, no trailing dot, no IPv6 literal, no leading-zero port). Directly it never
  connects to loopback, link-local (cloud metadata), multicast, unspecified, reserved or known
  metadata addresses, nor to a network its own container is attached to (read from
  `/proc/net/route`: the Compose network and every build network; a table it cannot read means
  no direct connection at all, 503, and so does any line it cannot parse or an IPv6 table that
  exists but cannot be read; a missing IPv6 table means IPv6 is off), nor to a range of
  `refused.json` (below), resolving once and connecting to a checked address (no DNS rebinding);
  other private addresses stay reachable, because a company index often is one. The head must
  arrive whole within 10 s and 16 KiB, strictly CRLF, one `Proxy-Authorization`, at most 64
  lines; at most 256 connections (503
  beyond, then closed without a thread), and at most 32 from one client network
  (`LAKANA_EGRESS__MAX_CONNECTIONS_PER_NETWORK`, #302): the most specific attached network that
  holds the client's address (a build's /29), or the address alone, counted from the accept,
  before the head, so idle connections count; past the cap 503 naming it, and past the cap and
  four answering threads the network's connections are closed at once (`process_request`), so a
  flood takes only its own threads. Builds set `UV_CONCURRENT_DOWNLOADS=16`
  (`requests.BUILD_DOWNLOADS`) to stay within it; a tunnel ends idle after 5 minutes and at the token's
  expiry. A released build's /29 rests until its token's expiry plus a minute before any network
  gets it again, running and resting networks counting together against the network cap. The
  rest lives in the launcher's memory, so every launcher start writes a new `egress.key`
  (`egress_token.rotate_key`, replaced in one step): no token from before the restart is valid.
  The proxy needs no restart: it compares the key file's inode, modification time and size at
  each connection and reads it again when they change; a failed read is not remembered, so the
  next connection tries again. `mint` refuses a token longer than `verify` accepts (the launcher
  answers the build with a refusal). With the docker runner an `http://`
  `LAKANA_RUN__INDEX_URL` is refused at worker start (`RunConfig`): the proxy tunnels https
  only. `LAKANA_EGRESS__UPSTREAM_PROXY` chains a company proxy, which then resolves and
  decides. Tasks with connections get tokens of purpose `task` through the same proxy (see
  "Task egress: connections, the proxy and the relay (M6)" below).
  In the Compose bundle the proxy runs as uid and gid 10001 with the base interpreter
  (`python -I -S`, standard library only) and reads `/run/lakana-egress/egress.key` (0640,
  root:10001, in a set-group-id directory 2750 root:10001) from the `egress-key` volume, which
  only `launcher` (writes) and `egress` (read-only) mount.
- **Docker's gateways and the operator's ranges.** The Docker host answers on the gateway of
  every Docker network (172.17.0.1 on the default bridge, one per Compose network), outside the
  networks the proxy is attached to, so a host service listening on `0.0.0.0` was reachable
  through NAT. The launcher lists `GET /networks` (all networks, no label filter) at start and
  at every network open (task, build, check: `_open_network`, after the network exists and
  before anything joins it) and writes every `IPAM.Config[].Gateway` (IPv4 and IPv6, as /32 or
  /128), `LAKANA_LAUNCHER__EGRESS_REFUSED` (comma-separated CIDRs or addresses, at most 64; a
  malformed entry or host bits set stops the launcher naming the entry; an IPv4-mapped entry is
  written as its IPv4 form, because `forbidden` maps addresses to IPv4 first) and its own network
  range, merged and sorted, to `refused.json` next to `egress.key` (temporary file and rename,
  0640 in the key's group, only when the content changed). Listing and writing happen under one
  lock, so an older listing never replaces a newer one. A failed listing stops the start; later
  it keeps the last set and logs; a `Gateway` that does not parse is logged naming its network.
  `dial` also refuses the Docker host's well-known names (`egress.DOCKER_HOST_NAMES`:
  `host.docker.internal`, `gateway.docker.internal`, `docker.for.mac.host.internal`,
  `docker.for.mac.localhost`, `docker.for.win.localhost`; any case, trailing dot) before any
  resolution, for every purpose, direct or upstream: on Docker Desktop they resolve to the host
  outside every gateway. The proxy reads the file like the key (again when its
  inode, time or size change; a failed read is not remembered) and refuses every address in it
  through `dial` (`forbidden(..., refused=...)`, checked before the test hook `reachable`, so
  no hook ever opens a refused range), direct or before an upstream proxy,
  for builds, tasks and connection tests alike; a missing or malformed file means no connection
  at all, 503 naming `docker compose logs launcher`. Each relay gets the same list, current at
  its start, in its plan.
- **Incident response.** When an environment may be poisoned (a malicious dependency or vendored
  package was deployed) or a worker may be compromised:
  1. Stop the workers (`docker compose stop worker`), so nothing builds or runs meanwhile.
  2. Remove the stack's task and build containers and their networks; the commands are in the
     docstring of `lakana_worker.launcher.service` (filter
     `label=lakana.launcher.stack=<project>`, where `<project>` is the Compose project name of
     the stack, not a Lakana project).
  3. Remove the built environments and the package caches:
     `docker volume rm $(docker volume ls -q --filter label=lakana.launcher.stack=<project>)`.
     Every environment is rebuilt from its lock on next use; a shared cache refills from the
     indexes.
  4. Rotate what a build or a task could have seen: the credentials of the registered package
     indexes the affected projects use, and `LAKANA_RUN__INDEX_URL`'s password if it has one.
     Restarting the launcher writes a new `launcher.token`; to make the cache key new as well,
     delete `cache.key` in the launcher's state volume before the restart (the shared caches
     then start empty).
  5. Redeploy the fixed project, then start the workers again. Review the audit log and the
     task logs of the affected projects for what ran meanwhile.

## Task isolation: the launcher (M7b, #38)

User documentation: `docs/site/how-to/run-python-tasks-in-containers.md`. The launcher is the one
remaining privileged component: it holds the Docker socket, which is root on the host. In the
Compose bundle it runs as its own service with `network_mode: none`, `cap_drop: [ALL]`, a
read-only filesystem and uid 0 only to open the socket, on the base interpreter
(`python -I -S`) from its own copy of its code (`/opt/lakana-launcher`), so no `.pth` file of a
dependency runs next to the socket. It listens on a Unix socket in the `launcher-socket` volume,
which only it and the workers mount; `launcher.token` next to the socket (0640, new at every
start) authenticates a worker, compared with `hmac.compare_digest`.

- **Nothing the caller sends reaches Docker as-is.** `requests.parse_request` accepts one JSON
  line of at most 512 KiB with exactly the fields of one of five operations (`FIELDS`: run,
  build, stop, status, cleanup), refuses repeated keys, and checks each value against a pattern
  or the operator's ceiling (`LAKANA_LAUNCHER__MAX_MEMORY_MB`, `MAX_CPUS`, `MAX_PIDS`, a week of
  timeout). `requests.run_container_spec` and `build_container_spec` fix every field that matters
  (user, capabilities, mounts, network, entrypoint, environment). Image references come only from
  `LAKANA_LAUNCHER__IMAGES`; host paths only from `LAKANA_LAUNCHER__INGESTION_ROOTS`, bind-mounted
  read-only and non-recursive at `/ingest/<name>`, only the roots a run names (the worker names
  the roots of the task's `directory` and `sqlite_file` connections). The settings
  refuse `/` and anything under or holding a system directory (`settings.FORBIDDEN_ROOTS`), the
  Docker socket's and the launcher's socket's directories; at start a probe container per root
  refuses proc, sysfs and devtmpfs mounts, sockets, pipes and device nodes. Docker resolves a
  symlinked root on the host, so the operator rules are documented in the how-to: a root is not
  a symlink, it and its parents are writable only by root, and the Docker group's id is none of
  10001 to 10003 (`_check_socket_group` refuses 10002 and 10003 and a world-writable socket).
  `test_launcher_requests.py` holds every hostile shape of the design trial.
- **Docker's subpath check is the second layer.** Code and scratch are subpaths of the work
  volume (`<attempt>/code`, `<attempt>/task`, the attempt name matched by `requests._ATTEMPT`);
  Docker refuses a subpath that leaves the volume through `..` or a link
  (`test_a_subpath_that_is_a_link_out_of_the_volume_is_refused_by_docker`, docker tier).
- **Standard library only, nothing else of Lakana** (import-linter contract
  `launcher-stands-alone`; `test_launcher_imports.py` keeps it off the worker's other modules).
  Any change to `lakana_worker/launcher/` gets a separate security review.
- **The network.** Each task or build gets a /29 from `LAKANA_LAUNCHER__NETWORK_RANGE`
  (`10.207.0.0/16`, private, a /24 or larger), internal and with an isolated gateway; at most three
  quarters of the range's /29s are in use or resting at once, and the live runs together hold at
  most `LAKANA_LAUNCHER__MAX_TOTAL_MEMORY_MB`. Both refusals are `EngineError`, which the worker
  reports as "runner unavailable" and retries. Engine 28 is required, and at start the launcher
  creates an isolated network and checks that Docker kept the option. A range that overlaps a
  route of the host's LAN shadows that route for the host: the how-to tells operators to choose
  a free range.
- **Builds.** A build container gets the code read-only, its environment volume and a uv cache:
  shared between builds with the same index set and credentials only when the build is wheels
  only (`no_build`), else private to its environment; never mounted into a task. It gets the
  credentials of the registered indexes its lock uses that have one (the worker decides which,
  `require_use` first), the operator's `LAKANA_RUN__INDEX_URL` with its password, and a per-build
  egress token (see "DockerRunner: the launcher client and environments" above for the proxy).
  A registered credential makes the build wheels only; the operator's index password does not.
  Build-time code of a dependency (an sdist, without a registered credential) sees the operator's
  index password and the token and can reach the granted hosts; it cannot reach anything else. The
  completion marker of an environment lives in the launcher's own volume (`launcher-state`), out
  of every build's reach.
- **Cleanup.** A container and its network are removed on exit, stop, timeout and a closed
  connection (a dead worker); `Launcher.shutdown` removes them on SIGTERM; each carries
  `lakana.launcher.deadline`, which a reaper enforces; at start the launcher removes everything
  carrying its stack label. It keeps the 10 most recently used environments
  (`KEEP_ENVIRONMENTS`) and removes a cache idle for 14 days.
- **Residuals, accepted:**
  - the shared kernel;
  - `no-new-privileges` off on snap Docker;
  - task images are named by tag and pulled once when absent: a tag repointed in the registry
    before the first pull is what runs (the release attests the images; the launcher does not
    verify attestations);
  - a task's network is the server's too: it reaches every port the server container listens on,
    and the REST API with its own token (as before). A task with connections reaches their
    endpoints as well, and nothing else (the residuals of that are under "Task egress" below);
  - a compromised worker holds the launcher token: it can start allowed images with its own code
    as uid 10001, mount any environment volume read-only by key, build into an environment not yet
    complete, stop a run of another worker only if it learns that run's id, and use any
    credential the worker can decrypt. `stop` and a closed connection act only on a run
    registered under the same owner (`_same_owner`; another owner's id gets the answer an unknown
    id gets), but the owner is **not** a secret: it is `<host>.<16 hex>` from `launcher-owner` in
    the worker's cache directory (`launcher_client.claim_owner`), and in the bundle every replica
    mounts the same `worker-cache` volume as the same user, so any worker can read every other
    worker's owner. What protects another worker's run is its id: 128 random bits
    (`uuid.uuid4().hex`) that `DockerRunner` and `DockerEnvironments` make per task and per build
    and never store or log (only the launcher logs it). The owner check closes the case where a
    `run` or `build` repeating a live id with another owner, refused as a duplicate (which tells
    only that the id is live), ended the first run when its connection closed. It cannot choose an image, a host path, a capability or a network;
  - while the launcher is down, tasks fail as "runner unavailable" and are retried; containers it
    started keep running until it starts again and removes them (their tokens are revoked by the
    worker when its call fails);
  - no disk quota for `/work`, environment volumes or caches (`LAKANA_RUN__VENV_MAX_BYTES` is
    checked after a build);
  - the network range can shadow a LAN route (above);
  - a launcher bug is host root.
- **Egress residuals, accepted:**
  - a direct connection may reach private addresses outside the networks the proxy is attached
    to, Docker's gateways and `LAKANA_LAUNCHER__EGRESS_REFUSED` (a company index often is one).
    The Docker host's other addresses (LAN, VPN or Tailscale, `virbr0`, Docker Desktop's
    `192.168.65.0/24`) are refused only when the operator lists them; the docs tell operators to
    list every one and to bind host services to loopback. A network made after the last listing
    is refused from the next network open on;
  - with `LAKANA_EGRESS__UPSTREAM_PROXY` the upstream proxy decides after the proxy's local
    check (numeric hosts, and for tasks and connection tests names that resolve here). A name is
    resolved twice, here and at the company proxy, so a split-horizon or rebinding name can pass
    the local check, and a name that does not resolve here is not checked at all. This is
    inherent: a CONNECT to the checked IP would break the name-based allow-lists of company
    proxies;
  - a tunnel whose writes block can outlive its token's expiry by up to the 300 s idle timeout.

### Task egress: connections, the proxy and the relay (M6)

User documentation: `docs/site/how-to/run-python-tasks-in-containers.md`, "Connections: what a
task reaches", and `docs/site/reference/connections.md`, "What a task reaches, and how". The
M7b posture (a task reaches the server only) stays the default for every task without
connections; a connection opens exactly its endpoints and nothing else.

- **The worker decides the routes, from the deployed manifest.** `python_tasks._connection_plan`
  reads the connections the bound entry declares (`BoundTask.connections`, never request input)
  in one select and computes each one's endpoints with core's
  `lakana_core.connections.endpoints.endpoints` (the same function the server's fetch uses). Only
  an isolated runner sends routes: `egress` (host:port pairs of `PROXY_KINDS`, at most
  `MAX_EGRESS` = 64, the token's pair capacity; with the deploy's 16 connections of at most two
  endpoints the real ceiling is 32 pairs, or the token's 8192-character payload for very long
  host names, which the launcher refuses with `EGRESS_TOKEN_TOO_LONG` and the worker turns into a
  permanent failure naming the asset and the split), `relay` (one `RelayRoute` per endpoint of
  `RELAY_KINDS`, listen ports from 15001, at most 16) and `roots` (the root names of
  `MOUNT_KINDS`, at most 16). Over a cap the attempt fails permanently naming it, before any
  process starts. The task gets the routing in its stdin description (`grant`, `relay_port`,
  `root_path`); the SDK's `fetch` compares the fetched kind with the routing's and the endpoints with the `grant` and raises the
  retryable `ConnectionChanged` when a connection changed during the attempt, caching nothing.
- **The launcher enforces them.** A run with `egress` gets the `egress` service on its network
  and a token of purpose `task` bound to the run's /29 and to its timeout and kill grace plus a
  minute, in `LAKANA_EGRESS_PROXY` (never `HTTPS_PROXY`, which libraries read unasked); a token
  copied into another task's container is refused (`this token belongs to another client
  network`), and a host:port outside it gets 403 naming `@asset(connections=[...])`. A run with
  `relay` gets its relay (below). A run with either while `egress` is not running is refused
  before any network or container exists (`EGRESS_MISSING`, a permanent failure with its own
  text). Every refusal of an address is the same `INTERNAL` reason, with the task's next step
  (`give the connection an address outside the Lakana stack (lakana connection update)`).
- **The connection check (`check` op).** Under the docker runner `ConnectionTestLoop`
  (`connection_tests.py`) asks `LauncherClient.check` with exactly the routes a task with that one
  connection would get, built by `python_tasks.connection_plan`, which `_connection_plan` uses
  too (a test compares both per kind): the `egress` pairs of a proxy kind, one relay route per
  endpoint of a database or `tcp` kind (ports from 15001, `relay_port` in the routing), the root of a mounted kind (`root_dir` `/ingest/<root>`). The worker's trust bundle is
  written into a private `attempt-check_*` directory (0700, under the work directory, removed when
  the check ends; `AttemptSweeper` sweeps a dead worker's); the launcher refuses a check naming any
  other attempt, so a check never mounts a task's. The worker claims a test for
  `LEASE_SECONDS` (`CHECK_WAIT_SECONDS` + 30, 120 s), so no other worker retakes a running check. The launcher (`Launcher.check`,
  `check_container_spec`) runs the check the task image carries, `CHECK_ENTRY` =
  `/opt/lakana-check-env/bin/python -I -B /opt/lakana-check/check.py`; the request has no image, command,
  environment, code or limit field, only `python` from `LAUNCHER__IMAGES`. The container runs as the
  task user with the fixed `CHECK_LIMITS` (256 MiB, 0.5 CPU, 64 pids, 30 s, kill grace 1 s), a
  16 MiB `/tmp`, no `/code`, `/env` or `/work`, only the attempt's `trust` subpath and the allowed
  roots, read-only. Its network holds no server (the connection and its secret travel on stdin): the
  egress service joins with a token of purpose `connection-test` when it has pairs, minted after the
  image pull, and its relay starts when it has routes; `stop`, the abandon watcher and `cleanup`
  treat a `check` name and its relay like a run's. A check's relay plan has `verdicts: true`: the
  relay reports a successful dial (`connected HOST:PORT`) as well as a refusal, and the launcher
  waits up to `RELAY_VERDICT_SECONDS` (20) for that verdict before it removes the relay, joining
  its reader before it closes the stream. The worker keeps at most 64 KiB of output; a
  `lakana-relay: refused` line decides the outcome first (source refusals map to `dns`, `refused`,
  `timeout`, `not_allowed`; the upstream proxy, the routing table and unknown texts to `failed`),
  then the last answer line, and through the relay an `ok` without the relay's `connected` line is
  `timeout` (the relay accepts before it dials, so the check's own `ok` proves only the relay); it
  masks the message again before storing it; no output reaches a log line.
  `test_connection_test_outcomes` proves the outcomes per route class on a real engine. A
  refusal, an unreachable launcher or no answer within `CHECK_WAIT_SECONDS` (90) records `failed`
  naming the launcher's log. `/opt/lakana-check/check.py` is a root-owned copy of
  `lakana/ingest/_check.py`, one file that never imports `lakana` or pyarrow: its module-level
  imports are the standard library's, and each credential step imports its driver inside itself
  from `_check.DRIVERS` (`adbc_driver_postgresql`, `adbc_driver_sqlite`, `pymysql`,
  `cryptography`; the `http` step adds `httpx` with its code); the AST guard `test_the_check_imports_only_the_standard_library_and_its_drivers` keeps
  it so. The check environment `/opt/lakana-check-env` is a venv on the image's own interpreter
  holding exactly the root `check` dependency group of `uv.lock` (`dist/check-requirements.txt`,
  exported by each workflow and by `docker_stack.build_task_image` before the build; installed
  `--require-hashes --no-deps --only-binary :all:`; tests derive the group and the image's import
  smoke from `DRIVERS`), owned by
  root and read-only (`chmod -R a-w`), installed before the setuid strip. `-I` keeps the script's
  directory, the environment and user site-packages out of its path (the venv's own site-packages
  stay), and `-B` writes no bytecode. An image without the environment is `failed` with
  `NO_CHECK_IN_IMAGE`: Docker's init exits 127 (`Init` is set), or an engine that starts the entry
  point itself fails the start, which reaches the worker as `LauncherUnavailable` naming
  `CHECK_ENTRY[0]`. Under the local runner the check runs on
  the worker's interpreter; a driver that does not import is `failed` with `UNAVAILABLE`, never an
  `ok`. Credential steps: PostgreSQL logs in through `conninfo` (every value quoted, a NUL refused;
  `sslrootcert` from `root_certificates`, shared with `sql.read`) and executes `SELECT 1` without
  reading it; MariaDB logs in through PyMySQL with the check's own TLS context or `ssl_disabled`
  (never PyMySQL's plaintext fallback), `local_infile=False`, on a socket the check opened (the
  relay under Docker); SQLite opens `file:<path>?mode=ro`. **A GCS key has one destination:** its
  `token_uri` must be `https` and its host and port a `token` endpoint of the connection (core
  gives `oauth2.googleapis.com:443`), else `credentials` and nothing is signed or sent, under either
  runner; the `token_uri` is parsed once, strictly (no whitespace or control character, no user, a
  port that parses and is declared, never 0); the RS256 assertion (read-only scope, 600 s) goes
  there over the check's own `_exchange` (the CONNECT tunnel of `LAKANA_EGRESS_PROXY` when set,
  verified TLS, no redirect followed, 64 KiB read), as the access token goes only to the
  `GCS_URL` listing. The key, the assertion and the token never enter a message, nor does the
  key's `token_uri` (a refusal names at most its host, and a port other than 443). **An `http`
  secret** is checked with one `GET` of the base URL over the same `_exchange`, with the
  connection's `ca_certificate`; a header value outside printable ASCII is `credentials` before
  anything is sent (a line break would add a header); `oauth2` posts the client credentials
  (`client_secret_post`) only to an `https` `token_url` whose host and port are an endpoint of
  the connection (`token`, or `service` for a token URL on the base URL's host and port, which
  core's `endpoints` declares once), else `failed` and nothing is sent; the basic header and the
  access token are masked like the secret. Every message is
  masked and its control characters escaped (`_safe`, a copy of `safe_name` a test keeps equal). No
  module constant of `_check` is named like a credential (a test): CodeQL's
  `py/clear-text-logging-sensitive-data` reads such a name as a secret (alert #66 was a message
  constant named `MARIADB_NO_SECRET`).
- **What a task cannot reach, connections or not**: another task's network (each run its own
  /29; the relay and the proxy refuse the launcher's whole range), the Compose stack (attached
  networks; the relay sits on the outward network, the stack's `default`, so SeaweedFS's 18333 and
  Postgres are refused by construction), loopback in every spelling, link-local and metadata, the
  gateway of every Docker network and the Docker host's well-known names, and the ranges of
  `LAKANA_LAUNCHER__EGRESS_REFUSED`.
- **Proved on a real engine** by `test_docker_task_egress_integration.py` (docker tier, see
  `docs/agent/testing.md`): a declared HTTPS target through the proxy with the trust bundle, a
  database and a `tcp` route through the relay, an undeclared host, the metadata address, the
  stack's server, a service on the egress service's network in no refused range (the
  attached-network rule alone), the default bridge's gateway, a configured range (refused with it, reached
  without), a borrowed token, a client outside the task's network, and teardown after exit, stop
  and timeout. The tests reach their source on a network the proxy and relay are attached to
  through two test hooks that are never settings: `EgressSettings.reachable` and
  `LauncherSettings.relay_reachable` (carried as the relay plan's `reachable`, at most 4 IPv4
  networks, always present and empty in production; `load_settings` refuses a variable of that
  name). A refused range wins over both (`egress.forbidden`'s `refused`), and so do the
  never-reached addresses (`egress._never`: link-local, the cloud service addresses of `_NEVER`,
  multicast, unspecified, `240.0.0.0/4`), so the hooks cannot open a gateway, an operator's range
  or the metadata service; only loopback, where the tests' servers listen, reserved IPv6 that
  carries no embedded IPv4 address, and the attached networks stay theirs to open. An IPv6 address is also judged by every IPv4 address it carries
  (`egress._embedded_ipv4`, a copy of core's: mapped, compatible, 6to4, Teredo, NAT64), which a
  test keeps in agreement with core form by form.
- **Residuals, accepted:**
  - containers share the kernel (as for every task);
  - the egress token is in the task's environment: any code of the task can use it for the
    declared pairs, until the run ends (bound to the run's network and lifetime, so a copy is
    useless elsewhere and afterwards);
  - a declared host can receive the declared credentials and anything the task reads; the
    asset's `connections` are reviewed with its code;
  - the Docker host's LAN, VPN and other addresses are reachable unless the operator lists them
    in `LAKANA_LAUNCHER__EGRESS_REFUSED` (the docs say to, and to bind host services to loopback);
  - `tcp` traffic is encrypted only if the team's driver encrypts it; the relay never reads it;
  - a relay holds 64 MiB and 16 connections per route; a task can exhaust its own relay, never
    another task's;
  - an ingestion root is mounted whole (`_ingestion_mount`): a task reads every path under a root
    its connection names, other connections' paths included; the how-to says to give each group
    of data that some tasks must not read a root of its own.

### The relay (M6)

A task's database connection does not use the proxy (a database speaks its own protocol): one
relay container per run listens on one port per connection and forwards to exactly that
connection's target.

- **Where it runs.** Its own container from the egress container's image id, started between the
  task network and the task: network, relay, task, and on every path the relay is removed before
  the network. Entry point is the launcher's copy under `/opt/lakana-launcher` on the base
  interpreter with `-I -S`; standard library only. It joins the task network at the fixed address
  `relay_address(subnet)` (the /29's last host, alias `lakana-relay`) and the egress service's one
  other network (`_outward_network`; the launcher fails naming them unless there is exactly one).
- **What it listens on.** Only that address, one port per route (plan: `address`, `subnet`,
  1-256 `refused` ranges, 0-4 `reachable` networks of the tests' hook, empty in production, 1-16
  `routes`). It closes any peer outside the /29 and allows at most 16
  connections per port (the 17th is closed with a line naming the limit). A port not in the plan
  is refused by the kernel. A connection whose thread cannot start (`RuntimeError` at the
  process limit) is closed with a line naming the cause and gives its slot back, so the port
  keeps serving.
- **The checks.** Each connection resolves its target once and dials the address that passed
  `dial`, the proxy's shared check: loopback in every spelling the C library reads (`127.1`,
  `0x7f.1`, `2130706433`, octal), link-local and the metadata address, multicast, unspecified,
  reserved, every network the relay is attached to (so the whole Compose stack: it sits on the
  outward network), and the plan's `refused` ranges: every Docker network's gateway,
  `LAKANA_LAUNCHER__EGRESS_REFUSED` and the launcher's whole task-network range, attached or not
  (`relay_plan` adds the range when missing). More than 256 ranges fail the run before the relay
  exists, naming `docker network prune`. A refusal is
  one line, `lakana-relay: refused <host>:<port>: <reason>; give the connection an address outside
  the Lakana stack (lakana connection update)`, which reaches the task's log. An unreadable table
  fails closed.
- **Upstream proxy.** The same check now runs before a company proxy is asked: a numeric host is
  judged (one no resolver reads gets 403), and for tasks, connection tests and the relay a name
  that resolves here to a forbidden address is refused, since a company proxy on the Docker host
  would otherwise reach the host's loopback and the stack. A name that does not resolve here goes
  upstream. Builds keep their own literal rule (`_allowed_host`) and are not name-checked.
- **Limits.** Idle time is a week (a database may be silent through a long query; the proxy keeps
  five minutes). Container: user 65534:65534, `CapDrop: ALL`, read-only root, no mounts, 1 MiB
  `/tmp`, 64 MiB, 0.25 CPU, 290 pids (`RELAY_PIDS`: 16 routes of 16 handler threads and one
  accepting thread each, the main thread, Docker's init, 16 to spare), no-new-privileges as
  detected, labelled kind `relay` with the
  run's id, owner and deadline (the reaper removes it like any labelled object; `cleanup` spares
  the relay of a live run). It must report `lakana-relay: ready` within 10 s or the run fails with
  `the task's relay did not start: <its last line>` and no task container exists.

## The artifact store (M5c2b)

User documentation: `docs/site/reference/artifacts.md` and `docs/site/explanation/artifacts.md`. The
threat model's section "Artifacts (M5c2b)" says what an attacker can and cannot do. This section is
what a reviewer of code in `lakana_core.artifacts`, `lakana_server.api.platform.artifacts` and the
SDK's artifact modules has to know. The paragraphs "Artifacts and bound tokens" and "Reading an
artifact" under "Python tasks and bound task tokens" above belong to it.

**The write path: three requests, three authorizations.** All of it is `ArtifactService`
(`lakana_core.artifacts.service`); the routes only move bytes.

1. `POST …/uploads` → `begin_upload`. Order: authorize `WRITE_TABLE` on the name, `_require_attempt`
   (a bound scope without a run context is refused before the guard), `CREATE_TABLE` if the name
   is new, `ProtectedWriteGuard.check(ARTIFACT_VERSION)`, the kind of the name, then
   `parse_manifest` (limits). Only then the row is created and the artifact lock taken. The route
   runs `check_can_upload` before it reads a body of up to 16 MiB, so an unauthorized caller
   costs a lookup. It stores the upload (principal, task run and claim, expiry), bounded to
   `MAX_OPEN_UPLOADS = 16` per artifact, and `record_pending` runs in the same transaction.
2. `PUT …/blobs/{sha256}` → `receive_blob` authorizes `WRITE_TABLE` and **calls no guard**
   . A superseded attempt can therefore store bytes until its upload expires; it cannot
   commit them (see the threat model). The body is hashed on the way to storage;
   `BlobUpload.finish` verifies size and hash, takes the artifact lock and, under it, makes the
   object visible and inserts the `artifact_blobs` row.
3. `POST …/commit` → `commit_upload` authorizes `WRITE_TABLE`, `_require_attempt`, validates the
   sources, `guard.check`, reads each source's `READ_TABLE` (`resolve_lineage_sources`), takes the
   lock, opens the upload (same principal, and for a task the same task run and claim), checks that
   every file has a row, numbers the version above every row and every manifest object storage has
   seen, inserts the version, the lineage edges and the audit event, prunes, and calls
   `record_pending` **inside the locked transaction**, so a reclaim or a cancel that lands in between
   is seen (`FOR SHARE`). A repeated commit by the same caller returns the same version and writes
   nothing; it ignores its `sources`.

`abort_upload` authorizes `WRITE_TABLE`, takes the lock and deletes the caller's own open upload row;
it calls **no guard** on purpose (it writes no version and no byte, and a person who began
an upload under break-glass must not need a second reason to withdraw it). A superseded attempt can
withdraw the upload begun under its own claim.

`list_uploads` authorizes `READ_ENVIRONMENT`, then lists only the caller's own open uploads:
same principal and the same `(task_run_id, claim)` pair `abort_upload` accepts, so a task attempt sees
its own and a person never sees a task's. A row whose artifact the caller may not `WRITE_TABLE` is
left out. It never reads a manifest and has no "all principals" form. `delete_version` names a
version number in a kept group only if the caller `permits` `READ_TABLE` on the artifact, and merges
the groups when it does not, so the split by version does not leak; it names no upload, principal or
path.

Two things the delete answer newly tells are **accepted, not closed**. (a) A caller with
`DROP_TABLE` and without `READ_TABLE` learns that some other live version shares N files and B bytes
with the deleted one: that another live version exists and, with a file size they may already know,
whether the file survives. The 16-place cap per artifact already says as much about others'
uploads and the deleter already got the deleted version's size, so the added bit is small.
(b) Any deleter learns that somebody has an open upload naming files of this version (a count and
bytes, no upload, principal or path). `list_uploads` is a new route (`GET /environments/{env}/artifacts/uploads`)
that is not a new disclosure: it returns only the caller's own open uploads, filtered in SQL (see
above), and a malformed cursor is a 422 that echoes nothing of it.

**The lock, and the two orders that must never be reversed.** `lock_artifact` is a no-op
`UPDATE tables SET name = name` on the artifact's row: a row lock on Postgres, the write lock on
SQLite. Commit, blob finish, deletion, drop and each sweep step take it before any read their decision
depends on, and read with `populate_existing`.

- **Rows before bytes when deleting**. The version is marked and the `artifact_blobs` rows
  of files that no live version and no unexpired upload names are removed in one locked
  transaction; only then is each object deleted, one at a time, under the lock again and only while
  the file still has no row. A crash leaves bytes without rows (the sweep removes them), never a row
  without bytes. Do not delete an object first.
- **A file becomes visible and gets its row under the same lock**. While the lock is held,
  an object named by a hash with no row is garbage and needs no grace period. Do not call
  `StreamWriter.commit()` outside `BlobUpload.finish`.

Pins: `test_artifacts_store.py` (`test_the_lock_matches_only_an_artifact`),
`test_artifacts_service.py` (`test_the_lock_is_taken_before_a_file_is_checked_and_made_visible`,
`test_a_superseded_attempt_cannot_commit_a_version`,
`test_a_claim_reclaimed_between_the_check_and_the_lock_is_refused_under_lock`),
`test_artifacts_deletion.py` (`test_a_file_stored_again_before_the_bytes_are_removed_is_kept`,
`test_a_delete_between_the_lookup_and_the_lock_of_a_commit_loses_no_file`,
`test_deleting_a_version_keeps_a_file_another_version_shares`,
`test_an_open_upload_protects_its_files_from_deletion`), `test_artifacts_sweep.py`
(`test_the_sweep_never_removes_a_file_a_live_version_or_open_upload_needs`).

**What builds a storage path.** Only `blob_path(artifact_id, sha256)` (accepts exactly 64 lower-case
hex digits), `manifest_path(artifact_id, version)` (takes an `int` the service chose),
`artifact_prefix` and `dropped_marker_path`, all from an artifact **id**. Never a name, a manifest
path or a caller's path: a manifest path is a label that no storage call receives. A stored manifest
is untrusted too (`checked_hashes` raises `UnreadableManifest`, which stops every deletion for that
artifact). Pins: `test_a_damaged_manifest_never_becomes_a_storage_path`,
`test_a_hostile_manifest_path_is_never_echoed_raw`,
`test_no_storage_path_reaches_a_response`. The directory `artifacts/` of a storage root is reserved:
`ResolvedStorage.confine_to_root` refuses a table location inside it, so no table's data can be taken
for an artifact's.

**Bound-token rules for artifacts.** `BoundTask.output` and `BoundTask.keep_versions` come from the
project version manifest through `entry_output` and `entry_keep_versions`, as untrusted input. The scope
rules are the table rules (`READ_TABLE` on declared inputs, `CREATE_TABLE`/`WRITE_TABLE` on the own
asset, no `DROP_TABLE`); the guard adds the output kind (a table task cannot add a version, an
artifact task cannot write a table) and refuses `DELETE_ARTIFACT_VERSION` and `DROP_ARTIFACT` outright.
`BoundTask` has no input **kinds**: a token can download an artifact at any declared input name,
even one declared as a table (accepted, see the threat model). Pins:
`test_grants_authorization_bound.py` (`test_a_bound_token_reads_only_declared_artifacts`,
`test_bound_actions_are_the_task_token_actions_without_drop`),
`test_identity_bound_task_tokens.py` (`test_a_bound_scope_carries_output_and_keep_versions`),
`test_runs_lockdown.py` (the `_TABLE_REFUSAL` and `_ARTIFACT_REFUSAL` tests).

**No task token deletes.** `ArtifactService._refuse_run` refuses every principal with a task scope
(bound or not) or a run context, after authorizing `DROP_TABLE`. **`_refuse_run` is the only layer
that covers every form**; the others cover some:

| Caller | Refused by |
|---|---|
| Bound task token | its role (`BOUND_TASK_TOKEN_ACTIONS` has no `DROP_TABLE`, so authorization fails first), `_refuse_run`, and the guard in every environment (the destructive operations are not materialising, and a claim-form context is limited to its own asset's materialising writes) |
| Unbound task token (minted over REST) | `_refuse_run` alone in an unprotected environment: `TASK_TOKEN_ACTIONS` contains `DROP_TABLE` (as for tables), and the guard returns early for a caller without a run context. In a protected environment the guard refuses it too (a task token cannot hold `MANAGE_ENVIRONMENT`, so no break-glass reason can pass) |
| The worker's query-run form (a run context without a claim) | `_refuse_run` alone in an unprotected environment, because the guard's verdict for that form is `True` there (`own_asset_only` is off). In a protected environment the guard refuses it |

`DATA_ENGINEER` carries `DROP_TABLE`, so a person with that role may delete: only a run is refused. Pins: `test_a_task_token_of_any_form_never_deletes`,
`test_deleting_needs_drop_table_and_a_task_token_never_has_it`.

**Retention is decided from the manifest**. `_prune` reads `p.task_scope.bound.keep_versions`
and nothing else: never a request, a setting or a stored manifest. A person, a service account and a
token without a bound scope prune nothing. It runs inside the commit's transaction as the committing
principal and needs no `DROP_TABLE`: **whoever may deploy an asset controls its history, and there is
no way back.** Pins: `test_keep_versions_prunes_at_commit_as_the_same_principal`,
`test_a_retention_that_is_not_a_positive_number_prunes_nothing`.

**Authorize before lookup, and what each error may contain**. Every method authorizes on
the table-scope securable of the name before it looks anything up; listing authorizes
`READ_ENVIRONMENT` and shows only artifacts for which `permits(READ_TABLE)` holds. A caller without
the privilege gets the same 403 for an artifact, a version and a file that exist and that do not. No
message for one principal contains a name, hash, size or version of an object it may not read. The
exceptions are the writer's own: `begin_upload` says `a file with this SHA-256 is already stored
with N bytes, not M` and returns `missing`, which tells a writer which hashes **its own** artifact
holds (accepted: per artifact). Worker side: `_resolve_inputs` asks `permits(READ_TABLE)`
as the run principal before it looks at the catalog; for an unreadable artifact input it fails with
one text that holds whether or not the object exists. **One exception, a residual:** a grant revoked
after the worker resolved the version and before the harness downloads it lets the server's 403
reach the task as `reading input 'x' (name, version N) failed: ...`, which names a version that the
principal could read when it was resolved (threat model, "A grant revoked after the worker prepared
a task"). Pins:
`test_an_unreadable_artifact_and_a_missing_one_are_refused_alike`,
`test_a_caller_without_read_gets_the_same_answer_for_missing_and_existing`,
`test_a_caller_without_write_gets_the_same_answer_for_missing_and_existing`,
`test_an_input_the_run_principal_may_not_read_answers_as_one_that_does_not_exist`,
`test_artifact_service_authorization.py`.

**The consumer's copy (`lakana._artifact_tree.TreeWriter`).** The SDK treats the server's manifest as
hostile: its own copy of the path rules, every path checked again, each parent's real path inside
the target, files opened `O_CREAT | O_EXCL | O_NOFOLLOW` under temporary names and renamed after
size and SHA-256 match, a staging directory moved into place, nothing left at the target on failure
. A person's copy is 0600/0700; a task's input is sealed 0400/0500 by descriptor
before the rename. Pins: `test_artifact_tree.py` (`test_a_link_inside_the_tree_is_never_followed`,
`test_sealing_never_follows_a_link_put_into_the_tree`,
`test_a_staging_directory_swapped_for_another_one_is_noticed_before_the_rename`,
`test_download_refuses_when_the_disk_is_too_small`).

**The scan (`lakana._artifact_manifest.scan`).** It walks a local tree by descriptor
(`O_NOFOLLOW`, no path is looked up twice), refuses links, devices, sockets, pipes and files
hard-linked from outside, a name the server would refuse, and a file that changes
while it is read; it counts entries before it hashes anything, so a wrong path (`/`) ends in
moments; it hashes while it reads, and the upload opens the file again below its directory and
re-hashes what it sends. Everything in a directory is stored, **hidden files included**. The rules
exist twice, parity-tested. Pins: `test_artifact_scan.py`
(`test_scan_refuses_a_symbolic_link_and_names_it`, `test_scan_refuses_a_hard_link_from_outside`,
`test_a_directory_replaced_by_a_link_during_the_walk_is_not_followed`),
`test_artifact_manifest.py`, `test_artifacts_manifest.py`
(`test_a_path_that_leaves_its_directory_is_refused`,
`test_paths_that_collide_after_folding_are_refused`).

**The sweep (`lakana_core.artifacts.sweep`).** It deletes bytes unattended. What a restore or a
failover would leave behind is kept (a prefix without a row and a marker; a manifest object the
database does not know, and the files it names), but a file without a row is not safe: it goes once
it is older than seven days, or at once when a deleted version's manifest names it, unless a manifest
object the database does not know, a live version's manifest or an unexpired upload names it (one check per batch with `unreferenced_hashes`, the files kept are counted in `named_files_kept` and
logged once per artifact; from a consistent catalog that state cannot arise). Absence of a row alone is no reason; age and a deleted
version's manifest are. For an artifact with a row: expired uploads;
blob rows that no live version, no unexpired upload and no manifest object unknown to the database
names, then their bytes; an object without a row only if a deleted version's manifest names it or it
is older than `ORPHAN_BLOB_GRACE` (7 days); `.part` objects older than `max(upload TTL, 3600 s)`;
`manifests/<n>.json` only for a version whose **row** has `deleted_at`. A manifest object the
database does not know protects its files (at most `MAX_UNKNOWN_MANIFESTS = 20` objects of at most
16 MiB; more or unreadable leaves the artifact alone for the run) and is warned about. A prefix
`artifacts/<id>/` without a row goes only with the `.dropped` marker that `drop_artifact` writes
first and deletes last. A live manifest that cannot be read leaves that artifact whole. It never
deletes outside `artifacts/<id>/` and decides each deletion again under the lock. Bounds: one
single-flight thread of the worker that leads, a 300 s deadline shared between
environments, five consecutive failures give an environment up for the run, listings are iterated
never collected. `LAKANA_RUN__SWEEP_INTERVAL=0` turns it off and the worker says so at start. Pins:
`test_artifacts_sweep.py`, `test_artifacts_sweep_evidence.py`
(`test_a_restored_database_does_not_cost_the_versions_it_forgot`,
`test_a_marked_rowless_prefix_goes_and_its_marker_goes_last`,
`test_a_rowless_prefix_without_a_marker_is_left_alone_counted_and_reported_once`).

**Residuals of the artifact store, accepted.** Each is stated with what an attacker needs in the
threat model's "Artifacts (M5c2b)"; the list here is for reviewers, so that nobody "fixes" one by
accident or believes it closed:

- A reader of a model may infer its training data; row filters and column masks cannot apply to a
  file, and a grant on a namespace covers its models.
- A pickled artifact executes code in the consuming task; whoever can store a version (deploy on the
  producer, or `WRITE_TABLE` on the name outside a protected environment) can run code in every
  consumer that loads it.
- `BoundTask` has no input kinds (see above).
- The one bit: the kind of an unreadable object that another repository deploys is visible to
  a deployer who names it (N4: a repository's manifest is an input to the kinds that other
  repositories record whenever their deployer cannot read the object). Squatting an unclaimed name
  existed before artifacts.
- `receive_blob` has no guard call: a superseded attempt can store bytes until the upload expires.
- A download that fails mid-stream is still audited (the audit comes before the first byte);
  `ARTIFACT_DOWNLOADED` is one row per principal, token and version within the upload lifetime, not per
  file.
- A delete request that timed out at the client can still reach the object store after the
  artifact's lock is released; the same holds when the server ends the database session during a
  slow delete. A failed storage removal leaves a deleted version's files and its manifest object
  until the sweep.
- One account holds at most half of the slots for appends, history writes, artifact files and
  downloads of a process (`fair_slots`, `take_slot`); the tasks that run as it hold at most
  another half (`slot_holder`). Two accounts together can still hold all of one kind. Uploads and
  downloads have a minimum rate (`UPLOAD_MIN_BYTES_PER_SECOND`, `DOWNLOAD_MIN_BYTES_PER_SECOND`).
- A slow writer holds one of the two manifest decode slots while its body arrives (the read
  timeout at most); a principal holds at most one at a time, and a request that finds
  none free, or its principal's slot taken, gets 503 before its body is read.
- The sweep restarts an artifact's row pass at every run with a fixed time share: an artifact
  with more than about 200,000 distinct files is never finished (see the sweep module's "Known
  limits"; its summary line says so at the time limit).
- The worker's INFO log is visible to whoever reads its stderr: artifact names of
  every environment in the sweep's lines, and DuckDB's text for a refused spill file. No SQL, no
  parameter value, no token: with one exception since M5c3a: for an internal error of a query
  process the worker logs a WARNING with the end of that process's stderr (at most 2,000 bytes,
  escaped), which for an internal error of DuckDB itself holds DuckDB's message, the text the
  submitter is shown as well.
- This also means consumers outside the run (another run, a download) read a failed
  attempt's version as the current one.
- No disk quota on a task's output directory beyond what any task code can already write; the
  consumer's download checks the free space before it writes.
- An interrupted multipart upload leaves parts a listing does not show; the bucket's rule
  `AbortIncompleteMultipartUpload` is the control, and the operator sets it. A drop leaves empty
  `blobs` and `manifests` directories.
- A blob row whose bytes were lost from storage is not detected until a download fails; after a
  restore to a moment before a delete, re-running an asset with unchanged output does not repair it
  (the row says the file is stored); every version that has the file must be deleted first, and with
  manifest objects the database does not know a sweep must run before the re-run (and one that names
  the missing file must be removed).
- `keep_versions` deletes without `DROP_TABLE`, and a run that stored a version and then failed
  leaves it live with the previous one already pruned when `keep_versions=1`.
- The harness's residuals, below under "Residuals of the harness".
- Deleting an environment keeps its artifact rows, hidden, until the location sweep removes the
  environment's row after the undo period (#213); the rows then cascade and the bytes stay in
  storage, without a marker, so no sweep deletes them.
- Never point two deployments at one storage root: each would see the other's artifacts as leftovers
  (the marker rule keeps the sweep from deleting them, but nothing else protects them).
- The artifact list is paged (100 by default, filtered by read right before the cursor applies); the
  version list is not paged; the download route answers `GET` only and
  ignores `Range`.

**Residuals of the harness (#67, closed by descriptors).** The harness passes the descriptor it
pinned (`lakana._artifact_harness.pin`) to `client.artifacts.upload(..., dir_fd=...)`: the scan opens `.` or one name below
it, and the upload opens each file again from it (`LocalFile.dir_fd`), so neither `os.chdir` by a
thread of the asset's code nor a directory moved or replaced by a link redirects what is stored. A
download goes into `download(..., dir_fd=...)` below a copy (`_held_copy`, judged by device and
inode like `pin`'s) of the descriptor `make_workspace` opened on `inputs`; the path check before it
stays, to fail a visible swap with a clear message. Left: the consumer receives `inputs/<name>` as a
path, which the task's own code can make lead elsewhere after the download, and files changed during
the upload can fail it. Neither adds anything to what in-process code can do with the task's own
rights. Pins: `test_runner.py`
(`test_a_thread_that_changes_the_working_directory_during_the_upload_cannot_redirect_it`,
`test_an_inputs_directory_swapped_for_a_link_after_the_check_does_not_redirect_the_download`),
`test_artifact_scan.py` (`test_a_scan_by_descriptor_ignores_the_working_directory`),
`test_resources_artifacts.py`
(`test_a_download_by_descriptor_lands_in_the_pinned_parent_even_when_its_name_is_a_link`).

## Models (M8)

User documentation: `docs/site/reference/models.md`. The threat model's section "Models (M8)" says
what an attacker can and cannot do. This section is what a reviewer of `lakana_core.ml`,
`lakana_server.api.platform.models` and `lakana.resources.models` has to know. Everything in "The
artifact store (M5c2b)" holds for a model's files: a model is an artifact whose versions carry an
`MlModelVersion` row.

**The commit's checks, in order** (`MlModelService.commit_model`):

1. `ArtifactService.authorize_commit`: `WRITE_TABLE` on the name, `_require_attempt`, the
   artifact row (a missing name is `NotFoundError`), the sources' shape.
2. `model_task(p, ref)` (`lakana_core.ml.identity`): the caller's `BoundTask` has
   `output == "model"` (read from the deployed manifest at authentication, `entry_output`), its
   `asset` is this name, and it has a run context. Anyone else gets
   `PermissionDenied(MODEL_COMMIT_TASK_ONLY)`, after step 1, so it learns nothing step 1 did not
   tell it.
3. The record: the route parses it with `parse_model_record` (`lakana_core.ml.record`) before the
   service sees it. Exactly the known fields; every text bounded and free of control, format,
   surrogate, private-use and separator characters; counts bounded (`MAX_PARAMS`, `MAX_METRICS`,
   `MAX_FEATURES`, `MAX_TRAINING_SETS`, `MAX_TRAINING_TABLES`, `MAX_READS`); names of params and
   metrics match `NAME_PATTERN`; a metric is finite and not a boolean; an XGBoost `model_class` is
   one of `XGBOOST_CLASSES`. No message echoes a value except through `shown`.
4. The reads. `_attempt_reads` reads every succeeded, non-writing `TASK` query run of this
   principal whose token's `(task_run_id, claim)` is the caller's run context, whatever the
   record names. `restricted_json` is the union of all of their `restricted_tables`, and the
   lineage edges' `source_snapshot_id` (`snapshots=` of `CatalogService.resolve_lineage_sources`)
   comes from all of their `read_snapshots`, so leaving a read out of the record hides neither a
   policy nor a snapshot. `_filed_reads` then files reads under parameters: a parameter must be a
   declared input or training set (`MODEL_READ_NOT_AN_INPUT`); a named run must be one of the
   attempt's reads (`MODEL_READ_NOT_YOURS`, one text for a missing run and a foreign one) and may
   have read only tables within its parameter's reach (`_reach`: a table input and the tables
   behind it, a training set's spine and feature tables and those behind them, via
   `identity.task_tokens.tables_behind`, the bound token's own `readable` rule), else
   `MODEL_READ_OUTSIDE_INPUT`; a read the record leaves out is filed under the one parameter
   whose reach holds every table it read, and under none when zero or several do. Those filed
   reads' snapshots become `inputs_json[parameter]["snapshots"]`. Nothing the record says about
   snapshots or policies is read.
5. The training sets: each recorded one must have the deployed spine, time and feature tables,
   each feature table with the deployed key and time (`MODEL_TRAINING_SET_CHANGED`). Then
   `_check_training_columns`: each feature table's `columns` must equal, in order, the columns
   the deployed `FeatureJoin` names, or for a table taken whole the columns the table had at the
   snapshot the attempt's read saw (`columns_at_snapshot`, the snapshot's schema; for a read that
   saw no snapshot or a view, the table as described now), without its key, time or a history
   table's added columns (`whole_table_columns`, the function the worker builds the model task's
   read with). A table taken whole whose only difference is columns the record does not name got
   them after the worker prepared the task: `MODEL_FEATURE_COLUMNS_ADDED` (409), and another
   attempt names them. Any other mismatch is `MODEL_FEATURE_COLUMNS` (422); a snapshot not found,
   a table no read
   saw or the task may no longer read is `MODEL_FEATURE_COLUMNS_UNKNOWN` (409); an `OSError`
   reading metadata is `StorageUnavailableError` (503). The harness retries the 409s and the 503.
   Nothing is stored in any of them. Pins:
   `test_a_column_added_before_the_read_is_refused_for_another_attempt`,
   `test_a_feature_tables_columns_other_than_the_manifests_are_refused`,
   `test_a_whole_feature_table_is_judged_by_the_snapshot_its_read_saw`,
   `test_a_feature_table_whose_read_snapshot_is_gone_is_refused_for_another_attempt`,
   `test_a_feature_table_read_without_a_snapshot_is_judged_as_it_is_now`,
   `test_a_feature_table_that_cannot_be_read_now_is_refused_for_another_attempt`.
6. `ArtifactService._commit_version`: the guard, the lock, numbering, the manifest write,
   `ARTIFACT_VERSION_ADDED`, then `on_commit` adds the `MlModelVersion` row and
   `MODEL_VERSION_ADDED` in the same transaction, then `keep_versions` pruning. A repeated commit
   of the same upload returns the stored version and row and writes nothing.

`runs_code` is `record.format in RUNS_CODE_FORMATS`; the record has no such field and a request
that sends one is refused as an unknown field. Pin: `test_runs_code_is_the_servers_word`.

**Who may store a model version (D4).** `ArtifactService._refuse_model` refuses `begin_upload`,
`check_can_upload` and `commit_upload` on a name for which `is_model` holds (a recorded model
version, or a current deployment declaring `output="model"` for exactly this name) to everyone but
the model's own task, with `IS_A_MODEL`, or `IS_A_MODEL_HIDDEN` to a caller without `READ_TABLE`
on the name (it does not say "model"). The only exception is the model task itself
(`model_task`: a bound token whose own manifest entry says `output="model"`); every other caller
is asked both questions, an artifact task of the same asset included, because its run may be of
an older project version than the deployment that made the name a model
(`test_an_older_runs_artifact_task_cannot_store_a_plain_version_of_a_model`). Only when that run's
project version is the one version deployed in the environment are the manifests not read again:
the token's output came from the same manifest, so the answer is the same
(`runs_the_only_deployment`; with a second project deployed they are read,
`test_an_artifact_task_of_the_only_deployment_stores_without_reading_the_manifests`). A model task's plain `commit_upload` is refused with
`MODEL_NEEDS_RECORD`, so no model version exists without its record. A model task is judged by
the lockdown guard as an artifact task (`VERSIONED_OUTPUTS`): it adds versions to its own asset
and writes no table. Pins: `test_a_person_cannot_store_a_model_version`,
`test_an_upload_to_a_model_name_is_refused`, `test_a_model_task_cannot_use_the_plain_commit`,
`test_a_model_task_adds_a_version_and_writes_no_table`, `test_a_task_token_commits_only_its_own_model`.

**Reading a version: the record is filtered for its reader.** A record names tables (training
sets, inputs, and in `snapshots` the base tables behind a view an input read) and, in `restricted`,
the tables on which a row filter or column mask of the *trainer* applied. Shown as stored, the
first would name tables a reader may not read, and the second would tell a reader that a policy
exists, which the health-message rule ("Table health", "Health messages") forbids for anyone who
could not otherwise learn it. So every read (`get_version`, `list_versions`, `commit_view`) goes
through `MlModelService._shown`: one `permits_each` batch asks `MANAGE_POLICY` at instance scope
and `READ_TABLE` on every table the records name, then

- an input whose name the reader may not read is left out; a snapshot of an unreadable table is
  left out; a training set whose spine is unreadable is left out, and an unreadable feature table
  of a shown one is left out. No placeholder, no count;
- `restricted` lists a table only when the reader has `MANAGE_POLICY` (the policy listings' and
  the metadata graph's rule for policy nodes) and `READ_TABLE` on it; otherwise it is `[]`, the
  same as for a model trained under no policy;
- the features are shown to every reader of the model: they are the model's interface, which a
  scorer needs, and the file holds them in most formats (a residual in the threat model).

A task token reads with its own narrow scope through the same filter, and sees no run identifiers
(`withhold_producer`, as for artifacts). A name that is an artifact but no model answers 404
`NOT_A_MODEL` to a reader; every read route authorizes `READ_TABLE` before any lookup, so a model
and a missing name answer one 403. Pins: `test_a_version_is_shown_only_with_what_its_reader_may_see`
(core), `test_a_reader_sees_only_the_tables_it_may_read`,
`test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing`,
`test_a_task_token_sees_no_run_ids` (server).

**What deleting keeps (D6).** Deleting a version (by hand or by `keep_versions`) marks the
artifact version and frees its files as for any artifact; its `MlModelVersion` row stays, so the
listing shows it with `deleted_at`. Dropping the artifact deletes the row with it (`ON DELETE
CASCADE`). Pin: `test_keep_versions_prunes_model_versions_and_keeps_their_record`.

**The audit event.** `MODEL_VERSION_ADDED` carries `artifact`, `version`, `format`, `runs_code`,
`library`, `task_run_id`, `commit_sha` and `principal`, all in `SHOWN_FIELDS`; never a table name,
a feature, a param or a metric.

**Params and metrics as tables (D5, `lakana_core.ml.tracking`).** After step 6, outside the
version's transaction and after the artifact's lock is released, `MlModelService._track` appends
the version's params and metrics to `<model>__params` and `<model>__metrics`
(`write_tracking`). The rows come from the stored `MlModelVersion` row (the checked record), never
from the request; the write goes through `CatalogService.write_batches` as the model task `p`,
so grants, the audit (`TABLE_WRITE`), the lineage (one edge from the model at this version) and
the guard apply as to any write. What makes the two tables special, and who may write them:

- **The names are the deploy's.** `entry_tracking` names them from the model entry's `table`
  (never from its stored `tracking`), `manifest_tables` and `_produced_elsewhere_outputs` count
  them as the model's repository's tables (ownership clashes, Orphans), `deployed_definitions`
  says the model's file defines them (`defined_by`, `refuse_owned_drop`, `refuse_declared_name`),
  and `DeployService._tracking_issues` refuses an asset, another repository's asset or an
  existing object of either name (`TRACKING_CLASH`, `TRACKING_EXISTS`, or `TRACKING_TAKEN` to a
  deployer who may not read it: the check reads the rows, and where they do not settle it the
  metadata, whoever deploys). The rows settle it for a model that has stored a version
  (`records_table`), so such a deploy reads nothing from storage. Otherwise the deploy fails when
  the metadata cannot be read, and the reason goes only to those who may read the table, as a
  `ProjectIssue` withheld from every other reader of the deploy: `TRACKING_UNREADABLE` for a missing
  or broken file, `TABLE_STORAGE_UNREACHABLE`, `TABLE_STORAGE_REFUSED`, or `STORAGE_SECRET_UNUSABLE`
  for a missing or revoked storage secret (`DeployService._unsettled_issue`). Anyone else gets
  `TRACKING_TAKEN` for a broken file, and `NAME_UNCHECKED` whenever the storage could not be read:
  one text for all its causes, which does not advise to drop what may be the model's own table. What
  is left: since the files are read only for a managed table that no version records, `NAME_UNCHECKED`
  lets its reader infer that such a table holds the name while the storage is down. A dropped table
  of a reserved name is judged the same way (`_dropped_tracking_name`): the reason is
  `DROPPED_UNREADABLE`, and anyone else is told that the name is reserved, as for a name nobody had.
  `CatalogService._tracking_metadata` words every failure of these reads, for the model commit too;
  no text or log line has a path, a host or any of the file's content. A
  table is the model's own only when it carries the model's mark (`TRACKING_OF_PROPERTY`,
  `lakana.tracking-of` = the artifact id, set by `write_tracking` in the create's own commit;
  `create_table` refuses a `lakana.*` property and `commit_table` refuses setting or removing
  one, so no client forges it) or a version of its artifact records the table's id
  (`params_table_id`, `metrics_table_id`): `owns_table`. A lineage edge from the model is not
  enough, since any write that read the model leaves one. `write_tracking` applies the same test
  before it records or appends: any other table under the name is refused (`TRACKING_NOT_OWN`)
  and the version stays untracked. The mark also covers a crash between the create and its
  record. A model outside `bronze`/`silver`/`gold` is refused at parse
  (`MODEL_OUTSIDE_LAYERS`): no table could hold its rows.
- **The token may write them, the guard lets only the commit through.** `BoundTask.tracking`
  (from `entry_tracking` of the attempt's own manifest entry) widens `_check_bound_scope` by
  exactly `CREATE_TABLE` and `WRITE_TABLE` on those two tables. `ProtectedWriteGuard.check` then
  refuses, before any run-context or break-glass logic, every operation but
  `WriteOperation.MODEL_TRACKING` on a table a *current deployment* names as a model's tracking
  table (`_tracking_refusal`, `TRACKING_MESSAGE`, audited `PROTECTED_WRITE_DENIED` with
  `reason: model_tracking`): a person, another task, the model's own task through the table or
  Iceberg routes, a break-glass write, a drop or a rename. `MODEL_TRACKING` is passed only by
  `write_tracking` (`write_batches(..., guard_as=...)`, which `commit_table` inherits; no route
  sets it), and `_run_allows` allows it only for a claim-form run context of a live attempt whose
  own manifest entry is a model naming that table; without a claim-form context it is refused
  outright. Maintenance (`MAINTAIN_TABLE`) and governance never reach the guard and are unchanged.
  A tracking write does not move the task run's own chain of writes (`_advance_own_tip`).
- **Exactly once.** A version's rows are in a table when a lineage edge from the model's artifact
  at that version to the table exists (`_written_at`), which commits with the snapshot. A
  repeated commit appends only what is missing; the record's `params_snapshot_id` and
  `metrics_snapshot_id` (migration 0099; `0` for nothing to add) say what is done, and
  `tracked` is both set. Each append is pinned (`SnapshotPin`, read by
  `CatalogService._tracking_state` *before* the edge is looked for), so a concurrent write of the
  same rows that commits in between makes it fail and the retry finds the edge: two commits of
  one version at once append once. The ownership, the edge and the pin are of one table id; a
  table dropped and created again between two lookups makes the try start over. The internal `CatalogService._tracking_state` reads the pin
  and the properties without authorization and returns them only to server code. The `TABLE_WRITE` of the append carries
  `reason: model_tracking` and the attempt's `task_run_id`.
- **Rows from before 0099** (only in a database built from unreleased sources) get
  `tracking_due` false from the migration: never written, `tracked: null`. The ORM defaults it
  to true, so a new version is never silently left unwritten.
- **Failure leaves the version stored.** Any exception of the tracking write is logged (one
  Lakana does not expect, with its traceback) and the session rolled back; the answer says
  `tracked: false`, never a 500. `Models.store` repeats
  the same commit once; the harness then fails the attempt at phase `upload`, retryable
  (`TrackingIncomplete`). A retried attempt stores another version; the failed one stays live
  and current. Nothing at deploy checks that the run principal may create and write the two
  tables, so a missing grant repeats on every attempt (the reference says so).
- **D6.** Nothing deletes tracking rows: a deleted version keeps them, as it keeps its record.

Pins: `test_ml_tracking.py` (`test_a_commit_appends_params_and_metrics_rows`,
`test_a_repeated_commit_writes_missing_tracking_rows`, `test_a_deleted_version_keeps_its_rows`,
`test_a_person_cannot_write_a_tracking_table`, `test_another_task_cannot_write_a_tracking_table`,
`test_the_model_task_itself_writes_them_only_through_the_commit`,
`test_a_drop_of_a_tracking_table_is_refused_as_git_owned`,
`test_a_model_tasks_token_may_create_and_write_its_tracking_tables`),
`test_a_task_token_cannot_write_a_tracking_table_itself` (server),
`test_a_clash_with_a_tracking_name_is_refused`, `test_a_tracking_name_taken_in_the_environment_is_refused`,
`test_a_lineage_edge_from_the_model_does_not_make_a_table_its_own`,
`test_a_model_deploys_again_after_a_version_with_nothing_to_add`,
`test_two_writes_of_one_version_at_once_append_once`,
`test_a_version_stored_before_the_tables_is_neither_tracked_nor_pending`,
`test_a_failed_write_after_the_version_leaves_it_untracked`,
`test_renames_and_commits_cannot_reach_a_tracking_table`, `test_a_rename_onto_a_tracking_name_is_refused`,
`test_a_table_someone_else_made_under_the_name_never_becomes_the_models`,
`test_the_tracking_write_refuses_a_foreign_table_in_words`,
`test_a_marked_table_is_the_models_even_when_no_version_records_it`,
`test_an_unmarked_table_a_version_records_is_the_models`,
`test_a_model_with_a_version_deploys_while_storage_is_down`,
`test_a_deploy_that_must_read_a_tracking_table_says_why_it_cannot`,
`test_a_table_created_again_between_two_lookups_gets_the_rows`,
`test_no_route_creates_a_table_with_the_models_mark`.

**Loading a model in a consumer (D3, `lakana._model_formats.load_model`, `lakana.runner`).** A
model input's version comes from the worker (`resolve_version`, the only place a selector becomes a
version: a live pin, else the run's own version, else the current one) and must have an
`MlModelVersion` row (`VERSION_NOT_A_MODEL`). The harness reads the record first
(`client.models.versions.get`) and decides by its `format`, which the server took from the record it
checked and never from the file:

- `pickle` is refused (`ModelRefused`, not retried) unless the consuming project's
  `models.load_pickle` names the model; the refusal comes **before the file is fetched**, so no
  byte of it is on the task's disk. Only the description's `load_pickle` counts, which the worker
  takes from the consuming project version's manifest, filtered to the asset's model inputs.
- `skops`: `get_untrusted_types` first, then `skops.io.load(path, trusted=<this project's
  skops_trusted>)`; a type outside the consumer's own list is refused before `load`. The
  producer's list is not trusted by the consumer.
- `skops-arrow` (`_load_skops_arrow`, `lakana._model_parts`): a zip file with skops's entries and
  the model's pandas data as Arrow streams under `lakana/`. In this order, so that a crafted file is
  refused before anything in it is built: skops older than 0.16 is refused (the review read 0.16);
  two entries of one name are refused; so is a file that holds more than `MAX_UNPACKED` (2 GiB)
  unpacked, by the sizes the zip file states, an array file that is a zip itself and an entry that
  is read several times included (`check_size`; what skops builds from it may be larger, and the
  task's memory limit bounds that); so is any skops protocol but the one the reviewed skops writes,
  and any loader outside `_LOADERS`, because the names read in the file are the ones skops builds only
  for those (`_stored`); every type is checked; the listing `lakana/parts.json` and the Arrow data
  are read (exact keys and kinds, exactly the listed entries). The headers of an Arrow stream are
  checked before any of its data is read (`check_stream`, `lakana._model_arrow`): only the types
  and the one layout that `Table.from_pandas` and a plain write give, so no extension type but
  pandas's periods and intervals at any depth, nothing compressed, one record batch, one dictionary
  for each category column, no two columns on the same data, no other version of the format, and no
  header field or metadata that Lakana's streams leave out (`_only`). A model's pandas data may hold
  `SPARE` values (2 Mi) beyond eight for each byte of its streams, in all. Then
  `table.validate(full=True)` checks every length and position. Never add a type that the writer
  does not produce. Only then does skops build the model, and `put_back` fills in the data
  without calling a method of it. Trusted without the project's word are the types of
  `FORECAST_TYPES`, each with a review in `docs/agent/model-types.md`, only in the way skops was
  seen to store it (`_FORECAST_LOADERS`: skops trusts a name for every use, so a file could
  otherwise call a trusted class with arguments of its own), only with a version of the library that
  was reviewed (`_REVIEWED`), and `StatsForecast` only when the file holds no object of a library
  that only skops trusts. Never add a type without its review. A model is loaded once when it is
  stored and compared with the original itself, never a copy of it (`lakana._model_same`), so a
  version that would not load, or would load as something else, is never stored.
- `lightgbm`: `lightgbm.Booster(model_file=)`. `xgboost`: the class from `XGBOOST_CLASSES` when
  the record names one, else `xgboost.Booster`; a recorded class is never imported by its path.
- The reader never falls back to another format: a `skops` record on pickle bytes fails in
  skops, and pickle is never tried.

Every failure is an `InputError` at phase `inputs` naming the model and version; a library error is
wrapped (`LOAD_FAILED`), never a traceback of the library. Pins:
`test_a_pickle_is_never_opened_without_opt_in`, `test_a_pickle_is_not_fetched_without_the_projects_opt_in`,
`test_a_skops_label_on_pickle_bytes_never_unpickles`, `test_a_consumer_checks_skops_trust_itself`,
`test_an_xgboost_class_outside_the_map_loads_as_a_booster`,
`test_an_untrusted_type_is_refused_before_anything_is_built`,
`test_a_trusted_class_used_another_way_is_refused`, `test_a_file_with_two_schemas_is_refused`,
`test_a_file_of_another_skops_protocol_is_refused_before_anything_is_built`,
`test_an_unknown_way_to_store_an_object_is_refused_before_anything_is_built`,
`test_a_library_of_another_version_is_trusted_only_by_the_project`,
`test_a_statsforecast_with_an_object_of_another_library_needs_the_projects_word`,
`test_a_model_too_large_once_unpacked_is_neither_stored_nor_loaded`,
`test_a_file_too_large_once_unpacked_is_refused`,
`test_a_type_pandas_data_never_has_is_refused`, `test_a_layout_lakana_never_writes_is_refused`,
`test_a_stream_is_checked_before_its_data_is_read`,
`test_missing_values_are_counted_over_the_whole_model`,
`test_the_types_read_are_the_ones_pandas_data_is_written_as`,
`test_a_file_without_its_pandas_data_is_refused_before_anything_is_built`,
`test_a_pickle_renamed_to_the_format_is_refused`, `test_a_bad_parts_list_is_refused`,
`test_a_position_outside_a_column_is_refused`, `test_columns_of_different_lengths_are_refused`,
`test_a_model_is_compared_with_itself_and_not_with_a_copy`,
`test_putting_back_calls_no_method_of_the_model`, `test_a_type_is_trusted_only_with_a_review`.

**A scoring set's SQL is built from a record (`lakana_worker.python_tasks._scoring_set_reads`).**
The record's feature names and training tables are the trainer's word. The worker places each
feature in the table the record names, requires that table to be one the consumer's deploy froze
for the scoring set with the same key and time (`SCORING_TABLE_NOT_DEPLOYED`), so the read never
names a table outside the bound token's scope or the lineage the deploy decided, and builds the
join with `point_in_time_sql`, which quotes every identifier (`quote_identifier`, `quote_table`);
the run's time is a `TIMESTAMPTZ` literal of digits only. A hostile column name stays one quoted
identifier. The bound token's `_declared_inputs` adds the scoring sets' tables from
`entry_scoring_sets`, read all or nothing like `entry_training_sets`; a malformed entry refuses the
mint and invalidates a running token. Pins: `test_a_hostile_feature_name_is_quoted`,
`test_a_version_with_a_feature_table_the_deploy_does_not_read_fails_in_words`,
`test_a_bound_token_reads_only_its_scoring_set_tables`,
`test_a_malformed_scoring_set_entry_widens_nothing`.

**Deploy: model inputs, pins and cycles (`DeployService.model_inputs`, `pin_issues`,
`resolve_scoring_sets`).** A pin is checked against the environment's live model versions only
when the deployer may read the model; otherwise the same text is given, so it reveals nothing. A
scoring set takes another repository's training set only when the deployer may read the model, and
refuses (without naming it or its key) a feature table the deployer may not read, before any check
whose text names a feature table, its key or its columns. A model whose training set reads a table
that scores with it is refused, in the project and one hop into another repository's current
manifest, from both sides (`OWN_PREDICTIONS`): at the model's deploy, and at the deploy of an asset
that reads the model, plainly or through a scoring set (`own_prediction_issues`). The worker names
a version's table only to a run principal who may read it (`SCORING_TABLE_HIDDEN`). A spine column
named like a feature is refused at deploy when both tables' columns are known, and by the harness
for good (`ScoringSetRefused`) otherwise.

**Pointers (`lakana_core.ml.pointers`, #858).** A deploy writes what production scores with, so
who may set a pointer is the control. A deploy takes them only from the parsed `lakana.yaml` of the
commit being deployed: the worker passes `config.models.pointers` to `record_deploy` and
`record_dry_run`, never a manifest a client sends. A rollback (`_rollback_pointers`) restores the
`models.pointers` its target's own deploy recorded in that project version's manifest, a row only
Lakana writes, through the same `_record_pointers`, with the roller's read of each model asked as
`pointer_issues` asks a deployer's (an unreadable model reads as a missing version); a pointer it
cannot restore, or a stored `models` that does not validate, refuses the whole rollback. `ProjectConfig` refuses them at the top level, so one
environment's numbers are never copied into another. `DeployService.pointer_issues` (before the
record, with the deployer's read of the model: an unreadable model gets the text of a missing
version) and `_record_pointers` (in the record's transaction, against the manifest it builds) both
require the model to be trained by a Python asset of the deployed repository. `_record_pointers`
runs after the deployment's compare-and-swap, takes each pointed model's artifact lock in name
order (`lock_models`), checks every version is a live model version, and rolls back the whole
deploy otherwise. `ArtifactService.delete_version` and `_prune` read `pointed_versions` under the
same lock, so a delete and a deploy are ordered: the delete refuses a pointed version
(`model_version_pointed`, 409) and the deploy refuses a deleted one; a prune skips a pointed one. A
deploy removes only the pointers its own repository set (`StandingPointer.repository_id`, through
the project version that set it), and claims one it names at its standing version (`claimed`), so
a pointer always belongs to the repository whose `lakana.yaml` holds it; an undeploy removes them.
A reader of a deploy run is shown only the moves of models it may read (`DeployService._view`);
the two-pointers-on-one-version warning is stored as `{"warning", "tables": [model]}` and shown by
`_stored_warnings`' rule; `DeployService.job_version` leaves out the pointers of unreadable models
(`hidden_pointer_models`). Each move is a
row of `ml_model_pointers` (closed rows are history, never updated again) and a
`MODEL_POINTER_MOVED` event with the commit, the project version and the principal. Pins:
`test_only_the_training_project_sets_pointers`, `test_a_forged_manifest_pointer_is_not_trusted`,
`test_a_delete_racing_a_pointer_deploy_never_leaves_a_dangling_pointer` (SQLite, in turn), the two
Postgres tests of `test_ml_pointers_postgres_integration.py` (the second session waits on the
artifact lock held inside the first one's commit, in both orders),
`test_a_rollback_whose_pointers_cannot_be_restored_is_refused_whole`,
`test_keep_versions_keeps_pointed_versions`, `test_a_pointed_version_cannot_be_deleted_by_hand`.

#### A/B tests

**Declaring and recording them (`lakana_core.ab.tests`, #859).** A test changes which version
production acts on for a share of entities, so who may start one is the control, as for pointers,
and it follows the pointers' rules. The worker passes `config.models.ab_tests` of the parsed
`lakana.yaml` to `record_deploy` and `record_dry_run`, never a manifest a client sends; a rollback
(`_rollback_tests`) restores the `models.ab_tests` its target's own deploy recorded, through the
same `_record_tests`, or refuses the whole rollback (`ROLLBACK_AB_TESTS`). `ProjectConfig` refuses
them at the top level (`TOP_LEVEL_AB_TESTS`), a share above 50 % and more than one arm.
`DeployService.ab_test_issues` (before the record) and `_record_tests` (in the record's
transaction, after `_record_pointers`, against the manifest it records) both require the model to
be trained by a Python asset of the deployed repository and the arm to be a pointer of the same
`lakana.yaml`; a model the deployer may not read already fails `pointer_issues`, since the arm's
pointer needs a live version it may read. `_record_pointers` locks the tests' models with the
pointers' (`also_lock`, one name order). While a test stands under its name, a deploy or rollback
that moves or removes any pointer of its model is refused (`AB_TEST_POINTER_MOVED`,
`AB_TEST_OTHER_POINTER_MOVED`): every pointer, not only the arm, since the deploy cannot know which
one a scoring asset acts on, and that pointer is the test's control (so a stale pointer cannot
be removed mid-test either; accepted by the maintainer). Changing the arms' pointers under the
same name is refused too (`AB_TEST_ARMS_CHANGED`): a new arm is another version. A deploy ends only the tests
its own repository started (`StandingTest.repository_id`); an undeploy ends them. Every change is
a row of `ml_ab_tests` (one open row per model, a partial unique index) and a
`MODEL_AB_TEST_CHANGED` event with the commit, the project version and the principal. A reader of
a deploy run is shown only the changes of models it may read (`DeployService._view`); the arm
warning is stored as `{"warning", "tables": [model]}`; `DeployService.job_version` leaves out the
tests of unreadable models (`hidden_ab_test_models`). The assignment (`lakana_core.ab.assign`) is
public and needs no secret: anyone who knows an entity's key, the model and the test's name can
compute its group, as the reference documents; a test is not a way to hide which entities are
treated differently. Pins: `test_a_test_of_a_model_trained_elsewhere_is_refused`,
`test_ab_tests_only_under_an_environment`, `test_moving_an_arm_pointer_under_the_same_name_is_refused`,
`test_moving_the_pointer_scoring_assets_act_on_is_refused`,
`test_a_rollback_whose_tests_cannot_be_restored_is_refused_whole`,
`test_another_repositorys_test_is_not_ended`,
`test_a_reader_who_may_not_read_the_model_is_shown_none_of_its_tests`.

**Scoring with a split (`lakana_worker.python_tasks._resolve_split`, `lakana.runner._AbTally`,
#859).** The worker, not the task, decides which test a run scores in: `ab_test_at` reads the
test that stood at `Run.created_at` from `ml_ab_tests` of the run's environment, and the arm's
pointer is resolved on the server like the act pointer, under the same read checks; a test
whose stored arms do not read fails the task (`AB_TEST_DAMAGED`, at most 16 arms of at most
50 %), and an arm without a pointer fails it before it scores (`ARM_NOT_SET`). The description
hands the task the test's name, the model's name, the arms and the key columns, nothing it could
use to reach another model. The task process computes each row's group and `act`, and so do
the `ab_test` and `ab_group` columns it writes: like every prediction column they are what the
task wrote, as trusted as the task's code (a task can already write any `act`). The group
sizes it reports (`ab_sizes` of the result record) are the same: `runners.ab_sizes_of` drops a
record that does not read (at most 16 arms, non-negative counts) with a log line, and
`_group_sizes` keeps only the run's own test and arms, and for a replace or an append no more
rows than the attempt reports writing (a merge or history write reports the rows it changed). They travel as `TaskOutcome.group_sizes`, which `tasks._finish` runs in the
recording's transaction only for a success, after the check phase, as it does `drift_marks`:
an attempt whose checks fail, and whose table is set back, stores none. They are rows of
`ml_ab_test_runs` keyed by the task run (unique per arm); a recording replaces the rows of its
task run, so one tried again never meets them. A split asset whose act pointer is an arm of the
test fails before it scores (`AB_ACTS_ON_ARM`). They are counts of the table's own act rows, recomputable from the table,
and never feed a decision. Pins: `test_a_run_sees_the_test_of_its_creation`,
`test_an_arm_pointer_not_set_fails_in_words`, `test_damaged_arms_fail_in_words`,
`test_sizes_of_another_test_or_arm_are_dropped`, `test_sizes_that_do_not_read_are_dropped_with_a_log_line`,
`test_sizes_of_more_rows_than_written_are_dropped`, `test_a_merge_that_changes_fewer_rows_than_it_acted_on_keeps_its_sizes`,
`test_sizes_are_stored_when_passing_checks_clear_the_note_of_a_kept_table`, `test_sizes_are_stored_only_when_the_checks_pass`,
`test_a_recording_tried_again_replaces_the_sizes_of_its_task_run`, `test_acting_on_an_arm_fails_in_words`.

**Reading tests (`MlModelService.list_ab_tests`, `get_ab_test`, `ab_test_history`,
`ab_test_runs`; `lakana_core.ab.read`, #859).** Every read goes through `_model_row` first
(`READ_TABLE` on the model, 403 with one text whether or not the model exists), so a test, a
change or the 404 `ab_test_not_found` is only ever said to a reader of the model. A test's group
sizes name a prediction table, so they follow that table's grant (D11): `_can_read` asks
`READ_TABLE` for every table of the test in one batch, the sizes of a table it refuses are left
out without its name, and only their count is said (`hidden_tables`), as deploy answers count
`hidden_pointer_models`. The view's newest sizes are the newest run among the readable tables,
so a hidden table's newer run neither shows nor shifts what is shown. A task token, which may read
a model it scores with, sees no deployer and no run identifiers, as for pointers. The history is
read back from the periods in `seq` order (written under the model's lock), never from times, and
a change of share is a period opened by the project version that closed the one before. Pins:
`test_sizes_of_a_table_the_reader_cannot_read_are_hidden_and_counted`,
`test_sizes_of_no_readable_table_are_null`,
`test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing_ab_tests`,
`test_a_task_token_sees_no_one_who_deployed_and_no_run_of_an_ab_test`,
`test_history_is_the_audit_trail_newest_first`.

**Outcome sets (`lakana_core.projects.outcome_sets`, `lakana.outcome_set`, #859).** An outcome
set reads two tables, so it follows a training set's rules exactly. The parser puts the spine and
the outcome table into the asset's `references`, so the DAG orders them first and the layer
rules judge them as inputs (`layer_rules._reads`). `resolve_outcome_sets` resolves both through
`_feature_lookup`, the same lookup a training set uses: a table the deployer may read, or one
another repository's current project version produces; a missing or unreadable table gets one
text that does not say which, an artifact is refused with that text withheld from a reader who
may not read it (`ProjectIssue.withheld`, per name), and the asset's own table is refused. The manifest stores the resolved set (`outcome_sets`, read back strictly by
`entry_outcome_sets`: exact keys, bounded lists and durations, `within` xor `at`), hidden with
the other set keys from a reader who may not read every table (`_HIDDEN_KEYS`). The bound token
reads the two tables and nothing else (`task_tokens._declared_inputs`); a malformed entry makes
the asset unrunnable at mint and at every verification, never readable in part. The worker
builds the SQL from the stored entry with `outcome_window_sql`, which quotes every identifier
and refuses a name an identifier may not hold; the run's time is written as a `TIMESTAMPTZ`
literal of digits and separators (the query guard refuses placeholders), and it is the run's
`scheduled_for`, else `started_at`, else `created_at`, and the lookup takes no outcome whose
time column is after it. The states depend only on that time, so every attempt reads the same
states; the bound is on the outcome's time, not on when its row was written, so an outcome timed
before the run's time but loaded between attempts can still change a retry's values.
The harness runs the read through the query API as the run principal, so grants, row filters
and column masks apply inside the correlated lookup (the rewrite masks at the table's CTE): a
masked value column arrives masked, and an outcome row a filter hides reads as no outcome, a
`known` row with a null `<name>_at`, which the reference documents. A model task's record files
an outcome set's reads under its parameter, with its two tables (and those behind them) as the
reach (`MlModelService._reach`), as for a training set. Pins:
`test_lineage_and_token_scope_include_both_tables`,
`test_a_malformed_outcome_set_entry_widens_nothing`,
`test_a_masked_outcome_column_never_arrives_unmasked`,
`test_a_filtered_outcome_row_reads_as_no_outcome`,
`test_the_token_cannot_read_a_table_the_outcome_set_does_not_name`,
`test_the_upload_names_the_spine_and_the_outcome_table_in_lineage`,
`test_the_read_is_pinned_and_evaluated_at_the_runs_time`,
`test_an_outcome_set_read_is_judged_like_an_input`,
`test_an_outcome_set_read_of_a_model_task_is_filed_under_it`.

**Reading pointers (`MlModelService.list_pointers`, `get_pointer`, `pointer_history`).** Every read
of a pointer is per model and goes through `_model_row` first (`READ_TABLE` on the name, 403 with
one text whether or not the model exists), so a pointer, a move or a missing pointer's 404
(`model_pointer_not_found`) is only ever said to a reader of the model. `ModelInfo.pointers` is
filled only for the models `list_models` already kept after its per-model check;
`ModelVersionView.pointers` only behind `list_versions` and `get_version`. A task token sees the
versions and commits but not `deployed_by` nor `project_version_id` (`is_task_caller` in the
routes), as it sees no run identifiers of a version. History is read from the rows alone; who
moved or removed a pointer is `replaced_by_principal` (migration 0101), written by
`apply_pointers` with the row's close. Pins: `test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing`
(core, `test_ml_pointer_reads.py`) and
`test_a_reader_without_read_gets_the_same_answer_for_missing_and_existing_pointers`,
`test_a_task_token_sees_no_deployer` (server).

**Scoring by pointer and in shadow (`lakana_worker.python_tasks._resolve_pointers`, `lakana.runner`,
#858).** Which version a pointer names is read by the worker, never by the task or from a manifest:
`MlModelService.pointer_at` returns the row of `ml_model_pointers` that stood when the run was
created (`set_at <= created_at` and not replaced by then), so a deploy that moves a pointer during a
run changes nothing for it, and the task description only carries the numbers the worker chose. An
acted-on pointer that did not stand fails the task for good (`POINTER_NOT_SET`, `upstream_missing`);
a shadow one is left out with a worker log line; a version deleted since fails with `code_changed`.
The bound token's scope stays what the deploy froze: `resolve_scoring_sets` adds to a scoring set
the feature tables of every version the environment's pointers name
(`scoring_sets.with_pointed_tables`, recorded as the entry's `pointed`), only when the deployer may
read them all, and otherwise refuses without naming them (`POINTED_UNREADABLE`). The pointers it
reads are this deploy's `lakana.yaml` over the other repositories' standing ones
(`environment_pointers`). A pointer moved later to a version trained on a table outside that scope
fails with `SCORING_TABLE_NOT_DEPLOYED` until the scoring project is deployed again, so another
repository's deploy never widens a consumer's token. A pointed table's key must be among the spine's
columns (`POINTED_SPINE_NO_KEY`, naming the table and the column only to a reader of the table,
`POINTED_SPINE_NO_KEY_HIDDEN` otherwise), checked at run time because the deploy cannot know the
version a pointer will name. The deploy's selector warnings (`selector_issues`) are given only for
models the deployer may read; each names the asset it is about and is stored as
`{"warning", "tables": [model, asset]}`, so whether an environment sets a pointer, and which asset
reads it, is shown only to the deployer and to a reader of both
(`test_a_selector_warning_is_shown_only_to_readers_of_the_model_and_the_asset`). The harness adds the prediction
columns from the description after the function returns, and refuses a returned column of the same
name in any case (DuckDB folds names), so an asset cannot mark its own rows as acted on. A table
write may name several versions of one source (`source_versions` takes a list; a repeated pair is
refused by `parse_source_versions`), each checked and recorded as its own lineage edge, as one
version is. Pins: `test_a_pointer_resolves_as_it_stood_at_a_moment`,
`test_an_unset_act_pointer_fails_in_words`,
`test_an_unset_shadow_pointer_is_skipped_with_a_log_line`,
`test_a_pointed_version_deleted_since_fails_in_words`,
`test_a_moved_pointer_with_an_unfrozen_table_fails_in_words`,
`test_a_pointed_versions_unreadable_table_is_refused_without_its_name`,
`test_a_bound_token_reads_the_union_and_nothing_more`,
`test_a_returned_column_named_like_lakanas_is_refused`,
`test_an_artifact_read_at_two_versions_names_each`.

## Models area (M8)

The web interface's Models area reads only the model routes, as the person, and adds no check of
its own. What each part reads, and why it reveals nothing the routes do not:

- **The models list** (`GET /environments/{env}/models`, PR A of slice 7). `MlModelService.list_models`
  asks `READ_TABLE` for every candidate in one batch and drops the others before the page is cut,
  so `q` (a case-insensitive substring of the dotted name, filtered in Python, never sent to the
  database as a pattern) cannot tell a reader that a model it may not read exists: the empty page
  is the same. `trained_at` is the current live version's `created_at`, which the reader sees on
  the version. `drift` (`model_drift_summaries`) sums up only the versions the model's standing
  pointers name, or its current version, and only live ones: a deleted version's results are
  never summed up. A summary holds a state, a count, a time, the run and the version, never a
  table name; it is what each of those versions' own `drift` already shows the same reader.
  `model_out(withhold_run=is_task_caller(...))` withholds the run's id from a task token, as
  `model_version_out` does. The drift summaries cost three statements per page, whatever its
  size; the rest of the list still reads each model on its own (`MlModelService._info`).
  Pins: `test_list_hides_models_the_caller_may_not_read_also_with_q`,
  `test_drift_of_a_deleted_version_is_never_shown`, `test_a_task_token_sees_no_run_id_in_the_list`,
  `test_summaries_cost_the_same_queries_for_one_model_or_a_hundred`.
- **The screens** (`ui/src/models/`, PR B of slice 7). The list reads `GET /environments` (the
  environments the person may read, for the picker and the protected mark), the tables tree (the
  namespaces of the filter) and the models list; it reads no models of an environment the person
  may not read, and starts again without a cursor whenever `q` or the namespace changes, as a
  cursor carries neither. A model's page reads the model first; on a 403 or a 404 it shows one
  refusal, worded alike for both ("You may not read this model, or there is no such page."), and
  sends no other request, so no later answer can tell a hidden model from a missing one. A
  version's page and a test's page do the same with their own read; a version number that is not
  one is "not found" without a request. The Overview reads the pointers and the running test;
  the Versions tab, the A/B tests tab, a pointer's history and a test's history and runs each
  read their own route. A test's `hidden_tables` is shown as a count, never as names, and the
  screens never infer what a route left out: a prediction table, a version or a model that is not
  in an answer is not mentioned. The Catalog's Overview of an artifact asks whether it is a model
  (`isModel`): only in an environment `GET /environments` lists, it reads the models list of the
  artifact's namespace with the dotted name as `q`, which answers 200 for a plain artifact too and
  lists only models the person may read, and links to Models only when the artifact is among
  them. It never asks the model route of an artifact, so a plain artifact costs no failed
  request. Every name a route returns goes through `VisibleText`/`markedText`,
  and a drift state, an A/B status, a change, a format or a pointer the interface does not know
  is shown as sent, with the `other` glyph. Pins: `ui/e2e-server/models.spec.ts` (`a person
  without read on the model is refused alike for every page`, `a reader sees sizes only for
  prediction tables they may read`), `ModelList.test.tsx` (the cursor restart),
  `unknownValues.test.tsx`, and the area's walk in `hidden-characters.spec.ts`.
- **A version's page** (`ui/src/models/VersionPage.tsx` and its tabs, PR D of slice 7). It reads
  the version once (`GET …/models/{name}/versions/{version}`), whose training sets, inputs and
  snapshots the server already cut to the tables the person may read, and shows exactly that: it
  never infers a table that was left out, and `restricted` (names a policy viewer may see) is shown
  only when the route sends it. The Training data tab reads the version's profile (`…/profile`),
  which belongs to the model: a reader of the model sees every feature's profile, as the CLI
  shows it. The Lineage tab builds "Trained on" from the version record alone; "Feeds" reads the
  declared lineage downstream of the model's dotted name, which keeps only what the person may
  read; "Scored by" groups the version's feature drift results (`GET …/models/{name}/drift`,
  `kind=feature`) by run and prediction table, so a run that wrote a readable and an unreadable
  table shows two rows and never lends one table's name to the other's results; a result whose
  `table` is null (unreadable or none) says "No table you may read" without telling the two
  apart. The Drift tab reads the newest run's results, as far back as the run (`days` past the
  route's 30), and, on demand, one column's last 30 days. Snapshot ids are 64-bit and kept as text
  (`exactIntegerMaps`), so no digit is lost. A model drift state, kind, measure, reason or profile
  state the interface does not know is shown as sent. Pins: `ui/e2e-server/models.spec.ts` (`a
  reader without the feature table sees the version without it`, `a version's drift and profile
  show for a reader of the model`), `scoredBy.test.ts`, `unknownValues.test.tsx` and the
  version's tabs in the walk of `hidden-characters.spec.ts`.
- **The comparisons** (`GET …/models/{name}/comparisons`, `ml/comparisons.py`, and
  `ui/src/models/ComparePage.tsx`, PR E of slice 7). The route reads the model first
  (`_model_row`), so a model the caller may not read answers the same 403 as a missing one,
  whatever lies downstream, and a table's name in the model's place is refused like any missing
  model. It then walks the declared lineage downstream of the model as the caller
  (`GraphService.lineage`, two hops, `READ_TABLE` per node; no `READ_ENVIRONMENT` walks nothing):
  a table the caller may not read is neither returned nor walked through, so a comparison behind
  an unreadable prediction table is not found either. Of the readable tables it examines at most
  the first 50 (`truncated` says so) and keeps those whose `table_columns` hold every column
  `lakana.compare` or `lakana.compare_groups` writes; as hidden tables never enter the 50,
  `truncated` cannot count them. The route reads names and columns only, never a row. The page
  reads the comparison list and, on **Show**, the table's rows through the Catalog's preview
  (`usePreview`), as the person: masks and row filters apply, a masked cell says so in every
  column (a masked `by` column masks the heads or groups), the masked columns are named above
  the rows, and a page that does not name them all (`masked_columns` null or cut) says a value
  may be masked; a person
  without the query right gets the Preview's sentence and no query is sent, and a table gone
  since the list was read says so. Versions come from `?versions=` and are read through the
  version route; a deleted version is named, a number that is not one reads nothing. The
  outcomes stay when the versions cannot be compared, but a refused version read shows the one
  refusal and sends nothing more. When nothing is found the page says how a table is found
  (through assets the person may see, which needs read access to the environment), the same for
  no table and for a reader without `READ_ENVIRONMENT`, so it tells neither apart. The table
  names, `by` values and group values go through `VisibleText`/`markedText`; a comparison kind
  or a state the interface does not know is shown as sent. Pins:
  `test_ml_comparisons.py` (`test_a_table_the_caller_may_not_read_is_not_listed_or_counted`,
  `test_a_comparison_behind_a_prediction_table_the_caller_may_not_read_is_not_found`,
  `test_a_reader_without_the_environment_walks_nothing`), the comparison tests of
  `api/platform/test_models.py` (one 403 whatever exists, a table's name refused as the model),
  `ui/e2e-server/models.spec.ts` (`a person without the query right sees the comparison tables
  and why their rows are not shown`, which reads the route's own answer for the hidden table),
  `OutcomeComparison.test.tsx` and the Compare page in the walk of `hidden-characters.spec.ts`.

## Table writes sent in parts (#22)
## Table writes sent in parts (#22)

A writer with more rows than one request may carry (`LAKANA_APPEND__MAX_BYTES`) begins an upload
(`POST .../tables/{name}/uploads`), sends the rows as numbered parts (`PUT
.../uploads/{id}/parts/{n}`, each read and checked exactly as an append's body, through
`_governed_arrow_write`) and commits once (`POST .../uploads/{id}/commit`), or withdraws it
(`DELETE .../uploads/{id}`). Code: `lakana_core.catalog.table_uploads`; the commit is
`CatalogService.write_or_create`, the same governed write as `replace`, so the guards, the schema
rules, `max_write_rows`, the audit event and the lineage are that code's.

- **Who may use an upload.** Only the principal that began it, and for a token bound to a task
  attempt only that attempt (task run and claim): every other caller, and a request naming another
  environment or table, gets the 404 of an unknown id (`UPLOAD_NOT_FOUND`), never a 403 that would
  confirm the id. Pins: `test_another_principal_sees_no_upload`,
  `test_another_attempt_of_the_same_principal_sees_no_upload`,
  `test_an_upload_is_not_found_under_another_table`,
  `test_a_bound_task_token_uploads_only_its_own_asset`.
- **Every check before the first part.** `begin` runs the write's own pre-check
  (`check_can_replace`, or `check_can_append` for an append that does not create its table), the
  protected write guard (`record_break_glass=False`) and the sources' read check, so a refusal
  comes before any rows are stored. The guard is asked again at every part and at the commit, and
  the commit re-authorizes inside `write_batches`. The break-glass reason is taken at `begin`,
  stored with the upload, and audited once, with the commit. Pins:
  `test_begin_refuses_what_a_write_would_refuse`, `test_break_glass_is_recorded_once_with_the_commit`.
- **A superseded attempt never commits.** A reclaimed attempt's token fails authentication; a
  principal carrying its claim is refused by the guard at a part and at the commit
  (`SUPERSEDED_MESSAGE`). The new claim's `begin` deletes the open uploads of the same task run
  under an earlier claim, with their parts. Pins: `test_a_superseded_claim_cannot_commit_its_upload`,
  `test_a_new_claim_clears_the_old_claims_uploads`, `test_a_reclaimed_attempts_token_cannot_commit_and_the_new_claim_clears_its_upload`
  (Postgres and SeaweedFS).
- **Committed once.** The commit first marks the upload (`committed_at`) by a compare-and-set in
  its own transaction, only while the upload still has the parts the commit read (a part that
  lands meanwhile is refused, `UPLOAD_PARTS_CHANGED`, never dropped); a second commit request
  while it runs gets `UPLOAD_COMMITTING` (409) and writes nothing. A commit refused or failed
  with an ordinary error (an `Exception`, which `write_batches` lets out only once nothing landed)
  clears the mark and can be sent again; one whose outcome is unknown (`WriteOutcomeUnknownError`)
  keeps it and records `commit_unknown`, so a repeat is answered `UploadOutcomeUnknown` (409, code
  `upload_outcome_unknown`, look at the table) and an append never lands twice. A cancellation or an exit keeps the mark
  too. An error of that record is logged and never replaces the write's own error
  (`test_an_unknown_outcome_is_answered_even_when_it_cannot_be_recorded`). A repeat while the first still writes is answered `UploadCommitRunning` (409, code
  `upload_commit_running`), the only answer the SDK waits on, by its code. A part sent once the commit has begun gets 409
  (`UPLOAD_CLOSED`). Once committed, the
  result is recorded and a repeated commit returns it for one upload lifetime from when the
  commit finished. The SDK resends a commit once after a lost answer (after `Retry-After`) and
  then asks again while the first still writes, until its timeout. Pins:
  `test_two_commits_at_once_write_once`, `test_a_repeated_commit_returns_the_same_result`,
  `test_a_failed_commit_can_be_sent_again`, `test_a_commit_whose_outcome_is_unknown_is_never_sent_again`,
  `test_a_part_that_lands_while_the_commit_begins_is_refused_not_dropped`,
  `test_a_long_commit_can_be_repeated_for_the_lifetime_after_it_finished`,
  `test_a_resent_commit_waits_for_the_first_to_finish`.
- **Where parts live, and when they go.** Parts are Arrow IPC files under
  `_artifacts/table-uploads/<upload id>/part-<n:06d>.arrow` in the environment's storage (the
  table's location cannot hold them: a first run has no table yet); the path is built from the
  upload's id and a number only. The commit deletes them; the worker's sweep
  (`sweep_table_uploads`) deletes every upload past `expires_at` (one
  `LAKANA_TABLES__UPLOAD_TTL_SECONDS` after its last part) with its parts. An upload whose commit
  has started is kept at least a day (`COMMIT_HOLD`). A part whose upload was deleted while its
  file was written (an abort, a new claim, the sweep) deletes that file itself, since no row names
  it any more. Pins: `test_a_part_whose_upload_was_deleted_meanwhile_leaves_no_file`,
  `test_expired_uploads_and_their_parts_are_swept`,
  `test_an_upload_whose_parts_cannot_be_deleted_expires_for_the_sweep`.
- **Bounds.** Each part: the append's body limits. Each upload: `max_write_rows` rows (counted at
  each part, enforced again by the write), `MAX_UPLOAD_PARTS` (100,000) parts, the first part's
  exact schema. Each principal: `MAX_OPEN_TABLE_UPLOADS` (16) open uploads.
- **Residual: storage between begin and expiry.** A principal with `WRITE_TABLE` can keep up to
  16 uploads of `max_write_rows` rows each in storage that are never committed, for one upload
  lifetime after the last part. The commit holds no append slot; it reads one part into memory
  at a time.
- **Residual: a part file of an upload that expires while it is written.** If the upload's
  expiry passes during a part's write and the sweep has already emptied its directory, the part's
  update fails on a row that still exists, the part is answered 404, and the file it wrote stays
  under `_artifacts/table-uploads/<id>/` with no row to name it. The window is one part's write
  at the very end of an upload lifetime; the file is at most one part.
- **The sign of life of a commit (#943).** A server process killed during a commit (SIGKILL, out of
  memory, an eviction) cannot record `commit_unknown`, and no setting bounds how long a commit runs, so
  the age of the mark says nothing. Instead whoever sends the commit again leaves a doubt
  (`table_uploads.commit_doubted_at`, the database's clock), and a thread of the process that runs the
  commit clears it every `COMMIT_BEAT_SECONDS` (10 s). A doubt that stands for `COMMIT_PATIENCE` (2
  minutes) makes the next repeat record `commit_unknown` and answer `UploadOutcomeUnknown`. Only somebody
  who may use the upload can doubt its commit. No clock of a server is compared. Pins:
  `test_a_commit_whose_server_was_killed_reads_as_unknown_within_minutes`,
  `test_a_slow_commit_that_still_runs_is_never_taken_for_dead`.
- **Nothing lands after `UploadOutcomeUnknown`.** A process that was only paused may go on. So the
  transaction that swaps the table's pointer holds the upload's row as its last step
  (`_SignOfLife.hold`, asked by `ProtectedWriteGuard.record_pending` after every check) and is refused
  once `commit_unknown` is set: its files are deleted, its caller gets `UploadOutcomeUnknown` too, and
  whoever looked at the table before sending the rows again is right. A commit that had landed before it
  was paused still records its result, and a repeat then returns that. Pins:
  `test_a_commit_that_was_paused_and_goes_on_never_contradicts_the_answer`,
  `test_a_commit_that_failed_after_it_was_taken_for_dead_is_not_sent_again`,
  `test_a_commit_in_its_last_step_is_not_marked_unknown` (Postgres).
- **Residual: what remains unknown.** Whether a killed commit landed is not worked out for the caller: the
  answer names the table to look at.

## Table locations: the claim, the fence and the sweep (#90)

User documentation: "The sweep" and "After a restore" in `docs/site/how-to/deploy-with-compose.md`.
This is the first part of the data-deletion design (drops as tombstones #94 and retention #87 build
on it). The code deletes table data unattended; the rule is the artifact store's: **a record exists
before the first file, and a directory without a record is never deleted.**

**The record.** `table_locations` (`lakana_core.models.table_location`): one row per managed
location, unique by absolute `location`, `CLAIMED | LIVE | DROPPED | ABANDONED`, the holder run,
`claimed_at`, `purge_after`. `table_id` has no foreign key on purpose (the record outlives a dropped
row); `environment_id` cascades, but a deleted environment's row stays until its last record is
gone (#213, below), so its tombstones are purged like any other. Migration `0042` backfills `LIVE` for every `ICEBERG` row with a metadata
file. A drop makes the record its tombstone (`DROPPED`, below); `0043` adds `dropped_table` and
`purge_started_at`.

**The claim.** `_prepare_table` ends with `claim_location`, which inserts and **commits** the
`CLAIMED` record; validation and refusal come before it, so a refused create claims nothing. Both
creates use it: `create_table` (the platform route and the Iceberg REST create, which writes metadata
before the row exists) and a create-mode write (`_write_new_table`, data files first). The holder is
`claim_holder`: the query run, else the worker's fenced run, else the run context's query run or task
run; `None` for a person.

**The fence.** `_publish_table` runs `UPDATE table_locations SET state='LIVE', table_id=… WHERE
location=… AND state='CLAIMED'` in the transaction that inserts the row and raises `ConflictError`
(`CLAIM_RELEASED_MESSAGE`) after a rollback when no row moved. The sweep moves a claim to
`ABANDONED` only under the same row's lock (`lock_location`, a no-op `UPDATE`: a row lock on
Postgres, the write lock on SQLite) and reads the row again under it. Whichever commits first wins;
the other sees it. Pins: `test_table_locations_postgres_integration.py` (both orders, two sessions,
two threads), `test_table_locations.py` (`test_the_fence_refuses_a_create_whose_claim_was_abandoned_meanwhile`,
`test_publish_location_moves_only_a_claim`), `test_table_location_sweep.py`
(`test_a_claim_published_between_the_listing_and_the_lock_is_left_live`,
`test_a_claim_abandoned_by_the_sweep_refuses_a_later_publish`).

**A failed create.** `_settle_failed_write` decides, for `create_table` too now. Known not to have
committed (a `LakanaError`, or anything before the commit was sent): `_release_location` makes the
claim `ABANDONED` (only from `CLAIMED`), deletes the files (`cleanup_location`, only objects strictly
below the location), and deletes the record only when every file is gone; a record that says `LIVE`
keeps every file. In doubt: the claim stays `CLAIMED`, the files stay, `WriteOutcomeUnknownError`
says the clean-up removes them once it has proven the commit did not land. A commit that landed
although it raised returns the table.

**The sweep** (`lakana_core.catalog.location_sweep`, in the worker's housekeeping, single-flight,
the artifact sweep's deadline, rotation and failure cap; `LAKANA_RUN__SWEEP_INTERVAL=0` turns it off
and the start-up line names it). Step 1 (expiries) is retention's: see "Retention" below. Step 2: a claim is resolved only when
its holder (a `QueryRun` or `TaskRun`) is in a final state, or, with no holder or one the catalog
does not know, after `LAKANA_TABLES__ABANDONED_GRACE_HOURS`; under the lock, `LIVE` if a `tables`
row's metadata lies under the location, else `ABANDONED` with `purge_after = now` and
`TABLE_LOCATION_ABANDONED` (no principal). Step 3: an `ABANDONED` or `DROPPED` record past
`purge_after` is purged only if its location is canonical, strictly inside `managed/` of its
environment's root and ends in `-<32 hex>`, and nothing in use is the location or lies inside it in
**any** environment (`location_in_use`: `LIVE`/`CLAIMED` records and `tables` rows; plus
`table_root_locations` with `nested_locations_within`; maintenance uses `other_table_locations`), and
`near_other_location` finds nothing, checked after those two (no other environment's root at,
inside, or from at or inside `managed/` around it, and none holding this root in its
`UNRECORDED_ZONES` (`raw/`, `artifacts/`, `_artifacts/`, whose files have no record); no `LIVE`/`CLAIMED`/`DROPPED` record other than its
own, and no table directory, at or inside it under any of the `readings` described in the #229
section below; an unreadable location on the same scheme fails closed): the spelling comparisons
above fail open on another spelling of the same place, so the purge counts `purges_blocked` and
logs `UNJUDGED_MESSAGE` instead. Before **each** delete,
under the record's lock, the record must still be purgeable and `location_in_use` false again; only
objects strictly inside the location with sane segments are deleted; the record goes last, with
`TABLE_PURGED` (`files`, `bytes`, `complete`); a pass that stops part-way records `complete: false`
and keeps the record. Directories under `managed/` that end in a table id, hold files and have no
record are counted (`unrecorded_directories`) and logged once per root and run, never deleted.

**Residuals, accepted.** A create whose claim was abandoned (its run ended, or the grace passed)
while its process still writes, for example a frozen worker that wakes up, can add files after the
purge: its commit is refused by the fence, and the files become a directory without a record. A
namespace created inside an abandoned location between the last check and a delete is not seen. A
delete in flight can outlive the lock when the database ends the session. After a restore, a create
that was in flight at the backup has a `CLAIMED` record: once the scheduler ends its run, the sweep
removes its files even if the table was finished after the backup (the docs tell the operator to
keep the sweep off and copy such directories first).

### Drops are tombstones; undrop restores exactly what the drop took (#94)

User documentation: `docs/site/how-to/drop-and-restore-a-table.md`. Code:
`lakana_core.catalog.tombstones`, `CatalogService.drop_table`/`undrop_table`/`list_dropped_tables`.

**The drop** (platform `DELETE`, `?purge=true`, the CLI, the Iceberg REST `DELETE` with either
`purgeRequested`) does, in one transaction: lock the `tables` row (a no-op `UPDATE`, so a commit
landing between the lookup and the delete is in the snapshot, not lost to it), take `now = db_now`,
`revoke_attached(..., table_id, now=now)` (every revoked row is stamped with exactly `now`), then
`tombstone`: only for an `ICEBERG` row whose derived root has a record that is `LIVE` **and names
this table's id**, under `lock_location`: `DROPPED`, `dropped_at = now`, `purge_after = now +
LAKANA_TABLES__UNDO_DAYS` (`now` for a purge or `UNDO_DAYS=0`), `revoked_policy_ids` = the
`RevokedPolicy` list, `dropped_table` = every mapped column of the row, of its `column_descriptions`,
of its `table_columns`, of its `table_references` and of its `table_measures` (the rows its id
cascades to); then
`TABLE_DROPPED` and the row delete.
The drop itself deletes no file any more (`purge=True` used to delete the metadata file in the
request). No tombstone, files kept: an `EXTERNAL` table, a view (no location), a table whose root's
record names another table (two legacy tables sharing a directory). A `DROPPED` record of another
table at the same root gets the later `purge_after`, never an earlier one, so the second table's
period is honoured too.

**The undrop** authorizes `DROP_TABLE` on the namespace scope (never on the old name's table scope:
a new table of that name must not lend its table grants) and `CREATE_TABLE` on the target name,
then the guard as `WriteOperation.CREATE_TABLE` (not a task's operation, so every task run context
is refused). It finds the newest `DROPPED` record of the name in the namespace, takes
`lock_location`, re-reads it, and refuses (rolling back first): not `DROPPED` or no snapshot (404),
`purge_started_at` set (409), `db_now >= purge_after` (409), namespace path gone (404), name taken
(409, `--as`), metadata file gone (409, `FILES_GONE_MESSAGE`). Then, in one transaction: the row from the snapshot (same id and metadata
location, namespace by path, the new name; an owner or description author deleted since becomes
`NULL`), its descriptions and columns, its declared references (with the environment of the
namespace it comes back into; a tombstone from before #250 has none), `restore_policies`, the record back to `LIVE` (cleared),
`TABLE_UNDROPPED` with the restored `{kind, id}` list, the guard's `record_pending`, commit. An
`IntegrityError` (a create won the name between the check and the insert, or the namespace was
dropped) rolls back and is reported as taken, or as a conflict to retry.

**Exactly the revoked policies.** `restore_policies` un-revokes a listed id only while its
`revoked_at` equals the record's `dropped_at` (the drop's own stamp), and sets `table_id` back (the
foreign key set it `NULL`) and the display-only `namespace`/`table`. A row revoked before the drop
was never listed; a row deleted since (its principal or group was deleted, cascade) is skipped; a
row stamped again since stays revoked. Revoking an already-revoked row is a no-op in the services,
so nothing else can change a listed row.

**The purge/undrop lock.** The sweep's `purge` first checks `location_in_use` (a restored table is
in use), then `_start`: under `lock_location`, the record must still be purgeable with
`purge_after <= now` (an undrop and a new drop since the listing moves it out), and it commits
`purge_started_at` before the first delete; each delete then rechecks the state under the same lock.
Undrop takes that lock first and checks the mark. So either undrop commits first (the sweep finds
`LIVE`, or a later `purge_after`, and deletes nothing) or the mark is committed first (undrop is
refused, even if the pass stops part-way: a started purge is never undone). The sweep's `now` is the
database time at its start, never later than the undrop's `db_now`, so a record the sweep finds due
is also past its period for an undrop. Pins: `test_table_undrop.py`,
`test_table_location_sweep.py` (`test_the_purge_is_marked_started_under_the_lock_before_its_first_delete`,
`test_a_record_no_longer_due_when_the_purge_starts_is_left_alone`), and the two-thread Postgres
tests in `test_table_locations_postgres_integration.py`.

**A dropped table nested inside another location.** `location_in_use` counts only `LIVE` and
`CLAIMED`, so `dropped_inside` (any `DROPPED` record strictly below the location, in any
environment) is checked too: before the mark, and again under the lock before each delete and
before the record goes. The outer purge then waits (`purges_waiting`, one warning per record and
run), stays due, and is retried by every later sweep until the nested table is restored (`LIVE`,
which blocks it as before) or purged itself. A nested `ABANDONED` record does not block: nobody can
restore it and its own purge is already due. Maintenance reads the other tables' locations with
`other_table_locations`: the `LIVE`, `CLAIMED` and `DROPPED` records and the roots of the other
`tables` rows, in **one** `UNION ALL` statement, so an undrop (DROPPED to LIVE plus the row) at the
same moment is in that snapshot either way; two queries let it fall between them. A dropped table
nested under the maintained table's `data/` is therefore never taken for its orphans. A record
leaves those states only through a purge, which deletes the files before the record, or as a
claim that never published turning ABANDONED (no table's data), and a create
claims before its first file, whose files are younger than the orphan cutoff; so maintenance does
not re-check per file under a lock (the sweep does, because it has no cutoff). Pin:
`test_a_nested_table_restored_while_maintenance_lists_locations_keeps_its_files`. As a last guard, undrop refuses
with `FILES_GONE_MESSAGE` when the snapshot's metadata file no longer exists, before anything is
written. Pins: `test_a_dropped_table_nested_inside_blocks_the_purge_until_it_is_restored`,
`test_the_outer_purge_follows_once_the_nested_drop_is_purged_itself`,
`test_a_table_dropped_inside_during_the_purge_stops_it`,
`test_a_nested_dropped_tables_files_are_kept_for_its_undo_period`,
`test_an_undrop_whose_metadata_file_is_gone_is_refused_and_restores_nothing`.

**Residuals, accepted.** A purge that is blocked after its mark (something in use appeared inside)
leaves a tombstone that can no longer be restored although its files are whole. The read history
(`table_reads`) of a dropped table is not restored. A grant to a group or principal deleted during
the period is gone with it. Tables dropped before this release have no tombstone; their directories
are only counted (`unrecorded_directories`).

### Retention: who may shorten, and the expiry by the system (#87)

User documentation: `docs/site/how-to/let-tables-expire.md`. Code: `lakana_core.catalog.retention`,
`CatalogService.set_table_retention`/`table_retention`/`set_environment_retention`/
`list_expiring_tables`, step 1 of the location sweep (`expire_due`).

**Rights (Q8 A).** `set_table_retention` computes the expiry before (`planned_expiry`, the rule
that applies now, exclusions ignored) and after (the new rule counted from now, since the change
bumps the row's `updated_at`). Shortened means: the new rule gives an expiry and the old one gave
none or a later one. The owner (`owner_id == p.id`) may do anything; otherwise a shortened change
authorizes `DROP_TABLE` on the table and any other change (later, or `never`) `WRITE_TABLE`. The
authorization goes through `authorize`, so a refusal is audited `AUTHORIZATION_DENIED` like every
other. A name with no table authorizes `WRITE_TABLE` before the 404, so a caller without it learns
nothing. The protected-environment refusal (`days`/`on` there) and the not-managed refusal come after
the authorization. `never` is allowed in a protected environment; like descriptions, retention is
catalog metadata, not data, so `ProtectedWriteGuard` is not called (an expiry never happens there
anyway). `set_environment_retention` authorizes `MANAGE_ENVIRONMENT` on the environment scope (so an
instance grant covers it), refuses `days` in a protected environment, and audits
`ENVIRONMENT_RETENTION_SET`. Audits: `TABLE_RETENTION_SET` (`days`/`on`), `TABLE_RETENTION_CLEARED`
(`never`), each with `shortened`, `previous` and `expires_at`, in the change's transaction.

**The clock (Q2 B).** Last activity = max(`created_at`, `updated_at`, the newest
`TableRead.last_read_at`). `updated_at` is the row's own `onupdate`: every commit's compare-and-swap
(`catalog/commit.py`) moves it, so do maintenance, a description or retention change, and an undrop
(which sets it to now). The snapshot's `timestamp-ms` is **not** used: the committing client writes
it, and a client that wrote an old one could make a table due at once. A rule by days counts from
the later of the activity and the rule's `retention_set_at` (the table's, or the environment's for
the default), so enabling a retention gives every table its full period. `on` is midnight UTC of the
day, whatever the activity; `check_rule` refuses today or earlier. Reads through Iceberg REST are not
recorded, and reads older than `LAKANA_TABLE_READS__KEEP_DAYS` are swept, so neither keeps a table.

**The expiry.** `expire_due` lists the candidates of one environment (managed, not `never`, with a
rule of their own or the environment's), computes each expiry with one query for reads, one for the
deployed manifests and one for names, and calls `expire_table` for the due ones, most overdue first,
up to the run's remaining `LAKANA_TABLES__MAX_EXPIRIES_PER_SWEEP` (shared by every environment), each
behind the sweep's `_tick` (deadline, shutdown) and `_guarded` (failure count). `expire_table` takes
the **environment's** row lock and then the **table's** (`lock_row`, a no-op `UPDATE` that keeps
`updated_at`), so a protection, a retention change or a commit in another transaction either
committed first and is seen, or waits for the drop. Under the locks it decides again from the
database: environment not protected; row still `ICEBERG`; `describe_retention` (with the deployed
assets read again) says due at the sweep's `now`; no `QueryRun` with a `write_mode` that is `QUEUED`
or `RUNNING` and names the table by `target_table_id` or `target_name` in the environment; no
non-terminal `TaskRun` of the table's dotted name in a run of the environment; and the location record
at the table's root is `LIVE` **and names this table** (`owns_live_record`), so the drop always leaves
a tombstone. A due table that fails one of the last two is counted `expiries_postponed`. Then
`tombstones.drop_row` (the code `drop_table` runs too: revoke with one stamp, tombstone, audit, row
delete) with `actor=None` (no `revoked_by`, no audit principal), `reason: retention`, the rule in the
detail, and `purge_after = now + max(LAKANA_TABLES__UNDO_DAYS, 1 day)`: an expiry can always be undone
for a day. The worker reads `LAKANA_TABLES__UNDO_DAYS` for this (the server and the worker must agree).

**Undrop of an expired table.** The restored row's `updated_at` is set to now, so it counts as
active and is not dropped again at the next sweep; an `on` day that has passed is removed (set by the
undropping principal, `retention_cleared: true` in `TABLE_UNDROPPED`). The snapshot carries the
retention columns; a `retention_set_by` deleted since becomes `NULL`.

**Never expired.** Protected environments (checked under the environment's lock, so protection wins
even over a retention set before it); assets of the current project version of any deployment in the
environment (dotted name in `manifest_assets`; a legacy dotted component can only make more tables
match, never fewer); a write queued or running; external tables, views, artifacts (only `ICEBERG` rows
are candidates); a table whose record is not its own `LIVE` one. Pins: `test_table_retention.py`.

**Residuals, accepted.** A write submitted after the check and before the drop's commit fails against
a missing table (the drop is undoable). A long REST append (no query run) that commits after the drop
is refused the same way. A deploy that adds the table as an asset concurrently can lose the race; the
table is a tombstone that undrop restores. The expiring listing and `table list` compute the clock per
request; the sweep decides again under the locks, so a listing can be stale but never makes a drop.

### Deleting an environment: tombstones, the restore, and the last purge (#213)

User documentation: "Delete and restore an environment" in
`docs/site/how-to/drop-and-restore-a-table.md`. Code: `lakana_core.catalog.environment_deletion`,
`CatalogService.delete_environment`/`restore_environment`/`list_deleted_environments`, and the end
of each environment's pass in the location sweep. Before this, a deletion cascaded every row and
left every file for ever (no record, so no sweep touched them).

**The deletion** keeps its refusals (`MANAGE_ENVIRONMENT` on the environment scope, protected 422,
deployed repositories 409) and runs in one transaction under the environment's row lock (`SELECT
... FOR UPDATE`, re-read). In this order: every `CLAIMED` record of the environment under its own
lock (`LIVE` when a row names it, an in-doubt create that landed, whose table is then dropped with
the others; else `ABANDONED` with the deletion's `purge_after`, so the create's publish fails);
every non-artifact row under its row lock through `tombstones.drop_row` (`reason:
environment_deleted`, the deleter as actor, one `now` for every stamp): a managed table becomes a
tombstone with its own policies, a view or external table leaves none (external files are never
deleted); then `revoke_attached(environment_id)` for what is left (environment and namespace grants,
artifact policies), listed in `environments.revoked_policy_ids`; task tokens of the name are
revoked; the row gets `deleted_at`, `deleted_by`, `purge_after` (`now + LAKANA_TABLES__UNDO_DAYS`,
`now` with `purge`) and `dropped_location_ids` (exactly the tombstones it made). Artifacts and
namespaces stay: the restore needs the namespaces, and an artifact has no tombstone of its own.
`ENVIRONMENT_DELETED` carries `tables`, `tables_without_tombstone` (a managed table whose root had
no record of its own: only uncatalogued, files kept, as a drop does), `purge_after` and `purge`.
`--purge` on a deleted environment moves its `purge_after` and every purgeable record's of it that
has not started to now, audited as a second `ENVIRONMENT_DELETED` with `already_deleted`.

**Hidden everywhere, by name.** `LIVE_ENVIRONMENT` (`deleted_at IS NULL`) is in every lookup of an
environment by name: `CatalogService._find_environment` (with the restore hint only for a caller
who `permits` `MANAGE_ENVIRONMENT`; anyone else gets the missing environment's message), the
`list_environments` filter, `_lock_unprotected_environment`, `identity` (so authorization resolves
no environment id and only an instance grant can apply), `QueryService`, search, secrets, project
lookups, artifact creation, the package-index and repository read checks, the worker's venv build,
and `StorageResolver.for_environment` (refuses one unless `include_deleted`, which only the
location sweep and the restore pass). The artifact and code sweeps skip deleted environments. The
name stays taken (`environments.name` is unique): a create of it is a 409 naming `lakana env
restore` and `lakana env delete --purge`.

**The fence against a create or undrop racing the deletion.** A create claims before its first
file and publishes with `_publish_table`: it flushes the row (SQLite's write lock), takes the
environment's row **share** lock (`lock_live_environment`), refuses with `ENVIRONMENT_GONE_MESSAGE`
when `deleted_at` is set, and only then runs the claim fence. The deletion holds the exclusive lock
while it resolves claims and drops tables, so a publish either committed first (the deletion, whose
listing runs after the claims step, drops its table too) or sees the deletion. A claim inserted
after the deletion (a create that found the environment earlier) is never published; the sweep
abandons it once its holder ended or its grace period passed. `undrop_table` takes the same share
lock before the tombstone's lock; `create_external_table` checks `deleted_at` on the row it locks.
The lock order is always environment row, then table row, then location record. A delete of
several tables (the deletion of an environment, and the last purge, whose cascade takes the
artifacts left) locks all of their rows first, `ORDER BY id FOR UPDATE`
(`table_locks.lock_tables_in_id_order`). Read recording (`record_table_reads`) takes the same
lock, one level weaker (`FOR NO KEY UPDATE`: it still conflicts with the deletion's, but not with
the `FOR KEY SHARE` of a foreign-key insert, so a deploy not yet committed does not block a query's
completion), on every table a query read before it writes a count, whatever its update of `last_read_at`
skips (an update a later read already fails locks no row), so the two wait instead of deadlocking
(#558; `test_table_delete_lock_order_postgres_integration.py`, both sequences, and a pending
foreign-key insert that read recording does not wait for). An expiry drops one table per
transaction and needs no such order. Pins:
`test_environment_deletion.py` (`test_a_create_whose_claim_came_before_the_deletion_is_not_published`,
`test_a_claim_made_after_the_deletion_is_never_published`,
`test_an_undrop_while_the_environment_is_deleted_is_refused`).

**The restore** authorizes `MANAGE_ENVIRONMENT` on the environment scope, locks the row, and
refuses (rolling back, nothing restored): no row (404), not deleted (409), `db_now >=
purge_after` (409), any listed record missing, not `DROPPED`, marked `purge_started_at`, or not
stamped with the deletion's `deleted_at` (409), any metadata file missing (409), a name taken
(409). Each listed record is locked before anything is written, so the sweep's `_start` either
marked one first (refused) or finds the record `LIVE` afterwards. Then each table through the undrop
helpers (`restore_table`, `refresh_restored`, `restore_policies`, `revive`, one `TABLE_UNDROPPED`
with `reason: environment_restored`), `unrevoke` of the row's own list at `revoked_at ==
deleted_at`, the row unmarked, `ENVIRONMENT_RESTORED`. A table dropped before the deletion is not in
the list and stays a tombstone; task tokens stay revoked.

**The last purge.** The sweep lists deleted environments with the others, resolves their storage
with `include_deleted`, expires nothing in them, and never makes a claim in one `LIVE`. After the
environment's purges, `purge_environment` takes the row's lock (`lock_row`), decides again (still
deleted, `purge_after <= now`, no `table_locations` row of the environment in any state), revokes
anything still active, records `ENVIRONMENT_PURGED` and deletes the row; the database cascades
namespaces, artifact rows, secrets, runs and the rest. A record is created only with a claim or by
the removal of directories without a record (its `ABANDONED` reservation, below); either insert
takes the row's key-share lock, so a record cannot slip in between the check and the delete.
A nested or shared-root location still blocks a purge as before (`location_in_use`,
`dropped_inside`, in every environment); the row then waits. Pins:
`test_the_row_stays_until_the_last_record_is_gone`,
`test_a_live_table_in_another_environment_on_the_root_is_never_purged`.

**The rows-only purge (#261).** The sweep skips a deleted environment whose storage cannot be
resolved (a root in a scheme `_parse_scheme` refuses, which older releases accepted), so its row
and name would stay. `CatalogService.purge_environment_rows` (`POST
/api/v1/environments/{name}/purge-rows`, `lakana env purge NAME --rows-only --yes`) authorizes
`MANAGE_ENVIRONMENT` at **instance** scope first (a grant on the environment's name is not enough,
as for create and re-root), locks the row, refuses 404 for no row, 409 when it is not deleted, and
409 unless the stored root alone says no release ever wrote a file behind it
(`storage.resolver.root_never_resolves`: a scheme `_parse_scheme` refuses, which every release
refused to open). A root with an fsspec chain (`::`) is refused too (409,
`ROWS_PURGE_CHAINED_MESSAGE`, naming the part before it): releases before 0.18.0 opened that part
and wrote files there, and the row is their only record (#261 re-review). It never calls `for_environment`: a storage secret bound to another use
(`SecretUseRefused`), a missing secret, a missing key provider or a wrong master key are settings
to fix on a storage that may hold every file, so they keep the row and its file purge (#261 review;
`test_an_object_store_whose_secret_cannot_be_used_keeps_its_row`). After the authorization it
takes step-up (`require_step_up`): the purge cannot be undone. Then
`environment_deletion.purge_rows`, in the lock order of the deletion and the last purge: the
tables of the environment in id order (`lock_tables_in_id_order`), its location records in id
order (`FOR UPDATE`), their delete, `revoke_attached`, an `ENVIRONMENT_PURGED` by the caller
with `rows_only`, `locations` and `storage_root` (where any files are; the records' own locations are not listed, their number is unbounded), and the row's delete, which cascades the rest; one commit. No
file is read or deleted. Pins: `test_environment_rows_purge.py` (refusals, instance scope, lock
order, the name free again) and its Postgres twin.

**Residuals, accepted.** An environment-scoped admin who deleted an environment cannot restore it
(the deletion revoked that grant; an administrator can). Views and external tables are not
restored. A view created through a lookup made before the deletion can land in the deleted
environment (no files; restored with it or cascaded with the row). Queued runs of a deleted
environment fail at the worker (the environment is not found). The artifacts' bytes are left in
storage after the row goes. Environments deleted before this release left no row and no record;
their directories are only counted (`unrecorded_directories`) and removed on request (next section).

### Directories without a record: listed, deleted on request (#229)

User documentation: `docs/site/how-to/clean-up-files-left-by-older-releases.md`.
`CatalogService.find_orphaned_locations` and `delete_orphaned_locations`
(`lakana_core.catalog.orphaned_locations`; REST `GET/POST
/api/v1/environments/{name}/orphaned-locations[/delete]`; `lakana env orphaned-locations`) are
the only code that deletes a directory the catalog has no record of, and only when an administrator
asks.

**Who.** `MANAGE_ENVIRONMENT` on `Securable.instance_scope()`, checked before the environment is
looked up: the walk sees every environment that shares the root, so an environment-scoped admin
is refused (and audited as a denial). A deleted environment is accepted by name (its leftovers
are the point); an unknown name is a 404 after the check. The delete then takes step-up
(`require_step_up`, #735): from a browser it needs a passkey touch within 15 minutes, checked
before the walk, since the files cannot be restored; a token is never asked, as for the purge.
The listing asks for none. Pins: `test_catalog_step_up.py`
(`catalog.delete_orphaned_locations`), `test_step_up_routes.py`.

**What is listed.** Only what the sweep's own walk (`_Run.unrecorded_directories`: id-suffixed
directories under `managed/` that hold files, never entering a known location or an id-suffixed
directory) finds, and then only if `_eligible` holds: `_Run._confined` (canonical, strictly inside
`managed/` of this root, ends in `-<32 hex>`); not `_Run._in_use` (`location_in_use` plus
`table_root_locations` equal or nested, every environment); no `table_locations` row in **any**
state at, inside or around it; no table's directory around it (the derived root, or for a metadata
file outside `metadata/` the file's directory); and `near_other_location` (the sweep's check too)
finds nothing: no other environment's storage root at, inside, or (from at or inside this
`managed/`, so also a root that *is* `managed/`) around it, and none that holds this root in its
`raw/`, `artifacts/` or `_artifacts/` (`UNRECORDED_ZONES`; listed as kept), however spelled, and no record or table location in a non-canonical spelling (doubled
slash, `.`/`..`, scheme alias such as `s3a`/`FILE`, percent escape) that normalises to one of
these. Canonical has one definition, `resolver.normalised_path` (empty and `.` segments
dropped, a leading `//` included, which `posixpath.normpath` keeps; `..` unjudgeable), and a `file`
location must be absolute with an empty host: `_is_canonical_uri`, `is_within_location` and
`spelled_canonically` build on it, and `create_environment` refuses a root that is not canonical
(`check_storage_root`, 422 naming the spelling to use; relative and host `file` roots, percent
escapes, glob characters and scheme aliases refused too). It also refuses (#231,
`locations.refuse_root_clash`, 422 naming the other environment, its root, the directory and a
root of its own, `<outer root>/<name>` when that one would be accepted) a root that is, or lies
inside, another environment's `managed/` or `UNRECORDED_ZONES` directory, or whose own such
directory is or holds another environment's root, compared under every `readings` spelling of
both and against every `environments` row, deleted ones included; a shared root (equal under some
reading) and one nested elsewhere in another root stay accepted, and a stored root that cannot be
read at all is skipped (the checks above fail closed on it). `update_environment_storage` cannot
change a root. Existing environments in such a layout are untouched and keep failing closed: the
listing names the other root with `HELD_PREFIX` ("move this environment to a root of its own")
instead of `UNJUDGED_PREFIX`. Pins: `test_environment_root_placement.py`.

**The root of the disk.** `check_storage_root` refuses `file:///` in every spelling (`file://`,
`FILE:///`, `file:////`, `file:///.`, `file://localhost[/]`; `ROOT_DISK_MESSAGE`, 422, suggests
`file:///data/lakana`). Many sites build paths with `root.rstrip("/")`, which turns `file:///`
into `file:`, and `fsspec.core.url_to_fs("file:")` (also `"file://"`) answers the **working
directory**: `FsspecStorage.__init__` (`fsspec_storage.py`), `ResolvedStorage.table_location`
(`file:/managed/...`), `CatalogService` external-table claims and maintenance's `root_prefix`
(`service.py`), `code_sweep._code_uri` and its grouping key, `orphaned_locations.target`, the
worker's `deploy.py` (`code_uri`), `task_integrity.py`, `pipeline.py` and `python_tasks.py`
(root prefixes), and `orphaned_locations._ineligible`'s `spelled_canonically` check. **Residual:**
an environment created at `file:///` before this refusal keeps those spellings: its files land
relative to each process's working directory; the sweep never purges its records (`file:/...`
is not inside `file:///managed` for `_confined`), and the leftovers command lists nothing for it
(`target` keeps `file:`), so its table directories stay; the sweeps of unreferenced code archives
and artifact files still run for it, in the worker's working directory. Do **not** fix one of these sites in isolation: `root_base`
(`resolver.py`, used by `near_other_location`, `child_location`, the sweep's `_Run` and
`root_relative_path` since #231) is safe only because every other site still fails closed on such
a root; giving `orphaned_locations.target` its real root alone would let `--delete` purge
id-suffixed directories under the server's working directory. The fix for users is a new
environment on a directory (upgrade note). `near_other_location` compares every
root, record (`record_states`; never the purge's own) and table directory under all `readings`:
percent-decoded up to three times, case-folded and NFC, `normpath` and, for `file`, `realpath`
(symbolic links), object-store keys literal and with `..` resolved, `abfs` reduced to the
container; a location with no reading (relative or host `file`, no scheme) blocks every deletion on
its scheme. Roots stored before stay and meet this check. New table and namespace names refuse `%`
(`refuse_percent_in_new_name`, through `check_new_name`, called only where such a name is created;
stored names stay usable). Residual: two paths to one directory
that only the kernel knows (a bind mount, a network share mounted twice) are not seen; operators
must not point two roots at one directory that way. A canonical other root makes the directory
not listed; any other match lists it as kept, with a reason naming the location. Glob characters
are taken literally (storage names are literal). A directory whose
newest file is younger than `older_than_days` (1 to 3,650, default 30), or has a file of unknown
age, is `recent` and never deleted. The listing writes nothing and records no event.

**A root in another scheme (#260).** `check_root_scheme` (`resolver.py`), called by
`create_environment` before `check_storage_root`, refuses a root whose scheme, lower-cased and
mapped through `SCHEME_ALIASES` (`s3a`/`s3n` → `s3`, `abfss` → `abfs`), is not
`StorageConfig.scheme` (`ROOT_SCHEME_MESSAGE`, 422, names the root, both schemes and a root from
`ROOT_SCHEME_EXAMPLES`). The scheme comparison is total over the text before the first `://`:
`StorageConfig.scheme` is one of `file`, `s3`, `abfs` (the REST schema has the same `Literal`),
and every value but the storage's own (and its aliases) is refused, so `local://`, `local:///`,
`local:///data`, `asynclocal://`, `memory://` and every other fsspec protocol (`gs`, `az`, `hdfs`,
`https`, ...) are refused for every storage scheme, and so are `s3://` for `file` and `file://`
for `s3`. The scheme alone does not judge a root: fsspec reads `a::b` as filesystem `a` over `b`,
and `url_to_fs` keeps only the part before the first `::`, so a chain *after* the scheme
(`file:///data/a/managed::memory:/dev` is `/data/a/managed`; `s3://bucket/x::file:/etc` is S3
`bucket/x`) passed both checks and let a new root reach into another environment's `managed/`
(found in the review of #262: writing through it overwrote prod's files). `check_storage_root`
therefore refuses `::` anywhere in a root, first, whatever the scheme (`ROOT_CHAIN_MESSAGE`, 422,
"cannot be an fsspec chain"; a chain before the scheme, `simplecache::file:///…`, meets
`check_root_scheme` first and gets the scheme message). `FsspecStorage.__init__` refuses `::` too,
so a chained root stored earlier fails closed at every `for_environment` before `url_to_fs` reads
it. `url_to_fs` on the root is Lakana's only fsspec call that parses a URL: table, metadata and
external locations reach pyiceberg's `FileIO` (`PyArrowFileIO`/`FsspecFileIO` take `::` literally,
probed) or DuckDB, and artifact and code paths go through `FsspecStorage._full` and the
filesystem object's own methods, which take `::` as part of a name. A root without `://` (`local:`, `/data`) has no scheme to compare and
is refused by `check_storage_root` (`ROOT_UNJUDGEABLE_MESSAGE`). An alias of the storage's scheme
passes this check and gets the spelling to use from `check_storage_root`. Why: the stored row has no
scheme column; `StorageResolver.for_environment` derives the scheme from the root
(`_parse_scheme`), so the scheme a client sent was dropped, and fsspec reads `local:` /
`local://` as the working directory (the hazard of "The root of the disk") and `memory://` as the
process's memory. `lakana env create` already sent the root's own scheme (`urlsplit`) and refused
anything but `file`, `s3`, `abfs`; the REST API and the SDK did not. **Existing rows** are left
alone: one in a scheme `_parse_scheme` does not know fails closed at every `for_environment`
(`Unsupported storage scheme`, 422): the table-location, artifact and code-archive sweeps count it
as a failed environment and touch nothing, `lakana env orphaned-locations` (with and without
`--delete`) is refused, so nothing of it lands in the working directory. **Residual:** deleting
such an environment works, but its purge never comes (the sweep skips it, `ValidationError`, each
run), so the row and its name stay until an administrator removes them with `lakana env purge NAME
--rows-only` (#261; "The rows-only purge" under "Deleting an environment" above). One created as `s3` with a
`file://` root (or the other way round) cannot be told apart from a correct one, since the sent
scheme was never stored: it has always been, and stays, an environment of its root's scheme.
`check_storage_root` also refuses an `s3`/`abfs` root (aliases and case included) whose normalised
path is empty or starts with `/` (`s3://`, `s3:///data`, `s3://.`, `abfs:///x`;
`ROOT_BUCKET_MESSAGE`, 422, shows `s3://bucket/lakana` / `abfs://container/lakana`): s3fs drops
leading slashes, so `s3:///data` is bucket `data` and an `s3://` root puts tables in bucket
`managed`, while the location checks compare the spelling as written. Existing rows are left alone
and keep that behaviour. Pins: `test_environment_root_scheme.py`.

**How it deletes.** Per directory: measure the age again, `_eligible` again, then insert and commit
an `ABANDONED` record (`purge_after = now`) for the location. `location` is unique, so a create
that claimed it first wins (the insert fails: kept) and one that tries later is refused. Then
`_Run.purge` with `audited=False` (no `TABLE_PURGED`), unchanged: the same shape check, in-use and
`dropped_inside` checks, `purge_started_at`, and per file, under that record's lock,
`location_in_use` and `dropped_inside` again, only objects strictly inside with sane segments,
the record last. A purge that does not finish (blocked, waiting, a storage error, an unjudgeable
path, the deadline) deletes the record again, so the directory is unrecorded once more and the next
call resumes it. The call has a 20-second deadline (half for the walk). One
`ORPHANED_LOCATIONS_DELETED` per delete call, with the caller as principal: `environment`,
`older_than_days`, `count`, `files`, `bytes`, `locations` (the first 100), `more_locations`,
`kept`, `complete`. Pins: `test_orphaned_locations.py` (each record state, nested and enclosing
tables and records, other environments' roots, the two claim races, a record appearing inside
mid-deletion, the deadline, rights).

**Never.** Nothing outside `managed/` of the named environment's root, nothing without the
canonical id-suffixed name, nothing a record in any state names, holds or surrounds, nothing a table
of any environment (deleted environments and tombstones included) uses, holds or surrounds, and no
file newer than `older_than_days`.

**Residuals, accepted.** The sweep's own (a process of an older release still writing into the
directory; a namespace or an environment root created inside it between the last check and a
delete; a delete in flight outliving the lock). A crash after the reservation leaves its
`ABANDONED` record, and the sweep then finishes the deletion the administrator asked for (with its
own `TABLE_PURGED`); a sweep running during the call can do the same. After a restore of the
catalog from a backup, a table created after the backup has no record and is listed like a
leftover: the docs tell the operator to keep `older_than_days` above the backup's age.

## Checks and the rollback (M5d-a)

User documentation: `docs/site/how-to/check-your-data.md`, `docs/site/reference/checks.md`. How the
phases fit together: `docs/agent/architecture.md`, "Checks: the task in two phases (M5d-a)". This
section is what a reviewer of code in this area has to know. Looking at the failing rows reads
a table at a named snapshot; that read is `load_table_at_check`, under "The one reader that is
not refused" below.

**Who counts.** The run's principal (`Run.run_as_principal_id`), as an ordinary read: the worker
submits `SELECT COUNT(*) FROM (<check>) AS lakana_check` through `pipeline.run_one`, so the same
resolve, rewrite and credential scoping apply as for any query of that principal, including its
row filters and column masks. The count is a `QueryRun` inserted `RUNNING` with `task_run_id`, and
is **never bound as the task's `query_run_id`**: it is not the task's write run, so the
protected-environment lockdown does not cover it and no write fence applies (it writes nothing).
It stores no result file; the number comes back to the worker through `on_result`. A count is
recognised by `store.is_check_count` (a task's own run with no write mode and no target, not
bound as the task's write), which the cancel
route (a refusal with its own text), the sweep (`CHECK_LOST_MESSAGE`) and the task path use. Its
`QueryRun` keeps what any query run keeps (its SQL and redacted error), readable by the principal
that ran it and by `MANAGE_ENVIRONMENT`.

**What a result may hold.** A `CheckResult` holds a count, the check's name and path, the snapshot
that was checked, the rollback outcome, one boolean and an error. `policy_applied` is one yes or
no: a row filter or a column mask of the run's principal applied to **any** table the check read,
not only the checked one. `error` holds an error type from a closed list
(`_ENGINE_ERROR_TYPES`) and a fixed sentence, never the database's own sentence, which can quote a
value of the table ("Could not convert string 'Alice Smith' to INT32"); a count refused for a
table the principal may not read, or one that does not exist, gets one text that names neither
(`ERROR_UNREADABLE`), because the query path answers both the same way. A check that raised
unexpectedly gets the exception's class name only. No row of the table is stored anywhere in the
result, and nothing may add one. Whoever may read the run may read its results (`RUN` or
`READ_ENVIRONMENT`); an environment's listing needs `READ_ENVIRONMENT`; neither route is a new
action.

**What a generated check's error may hold.** A check generated from an asset's header
(`TABLE/key_unique`, `TABLE/key_not_null`, `TABLE/ref_<column>`; `CheckResult.generated`) is
pre-checked by the worker inside `_count_one`, right before its count
(`lakana_core.runs.model_precheck.model_problem`), because a deploy has no output types. The
pre-check reads names and types from `table_columns`, never a value. A problem makes the check
`errored` without a count, so `block` sets the table back; a database error while reading is a
transient failure, like a failed count. Its `error` is one of the module's fixed sentences,
filled with the header's own column names, the checked table's name, the check's path and the
checked table's own column type (a float key), plus, for a column that matches only in case, the
checked table's own column name. It never holds a value. A reference's text **never names its
target or a type and never says whether the target exists**: a reader of the run may not be
able to read the target. A target that is missing, one the run's principal may not read
(`READ_TABLE`, asked before the target's columns are read) and one without the referenced column
get one text (`REFERENCE_UNCHECKABLE`), which points at the check's path, the asset's header line;
a type mismatch (`TYPE_MISMATCH`) points there too. Same rule as `ERROR_UNREADABLE`.

**Who rolls back.** The worker, for a running task on its own asset, with the **claim form** of
the run context (`RunContext(task_run_id, claim)`, built in `lakana_worker.task_checks._set_back`): the
third place that builds a run context, beside `pipeline.run_one` (the write run's form) and token
authentication. The rollback is a write by the run's principal on the task's own asset: in a
protected environment the guard allows the commit of the asset the claim names and nothing wider,
and re-reads the task run's claim before and after. **There is no route.**
`CatalogService.roll_back` and `commit_table(internal_rollback=True)` are called from the worker
only; `test_no_route_can_roll_a_table_back` (`test_no_run_context_on_the_wire.py`) fails if
`roll_back(`, `internal_rollback` or `after_swap` appears in the server's sources or a request
schema has a field named like a rollback, and the neighbouring test forbids a `RunContext(`
anywhere in the server. The rollback decides by what it finds under the requirement that the
table's current snapshot still be the one the run wrote (its tip, for a Python asset), so it can
never discard another writer's commit: that is `changed_since`, and the table is left as it is.
A database error never leaves the operation undecided: whether it landed is read back from its own
audit row (`TABLE_ROLLED_BACK`, for this task run and this claim, matched in SQL on the row's
detail, the claim compared as text so no stored value is ever cast) and from nothing a later writer can change. "This claim" is the caller's own run context's
(`RunContext.claim`, which the guard has just checked against the task run), read from the task run
only for a caller without one (#100): a stale caller is never told about a newer claim's row. Bookkeeping (the marker, the stamp, the audit row, the results' rollback outcome)
follows the pointer swap, in the swap's transaction; a rollback locks the table's row and then the
task run's, like a write, and holds no row lock across an upload.

**The two commit rules.** Both live in `CatalogService.commit_table` and so cover the Iceberg REST
route, the platform routes and maintenance alike.

- **C1: no commit may leave a table that has a current snapshot without one** (`_NO_UNPUBLISHING`).
  pyiceberg 0.12 can remove the `main` reference, and Lakana's commit applied it, for anyone who
  may write the table; readers would see an empty table. `roll_back` alone is exempt
  (`internal_rollback`), because it unpublishes a table on purpose and marks it. The cost is an
  engine that removed `main` deliberately; none is known.
- **C2: a commit that is not maintenance may give a not-published table a current snapshot only by
  adding that snapshot** (`_NO_SIDE_DOOR`), never by pointing `main` at one that exists: the
  snapshot a failed check kept under its tag would otherwise publish failing data by a side door.
  A commit that does give the table a current snapshot clears `unpublished_run_id` in the
  statement that moves the pointer.

**The answer to an Iceberg REST commit or create.** The commit route needs `WRITE_TABLE` and the
create route `CREATE_TABLE`, never `READ_TABLE`, yet the answer is the table's metadata: every
snapshot with its manifest list and summary, every ref (a failed check's tag among them), the
properties. `CatalogService.commit_answer` decides what goes back; the router
(`commit_table`, `create_table`, `_to_table_response`) only shapes it. The whole metadata goes to
a caller who holds `READ_TABLE` and whom `load_table` would not refuse (it calls
`_require_published` and `_require_not_kept`, as the load does). A bound task token is no
exception: it may write its own asset and not read it, so its answer is reduced like anyone
else's (`test_its_iceberg_commit_to_its_own_asset_answers_no_history`). Everyone else gets
`_ANSWER_WITHOUT_HISTORY`: format version, uuid, location, last column, partition and
sequence ids (not the time of the last change), and only the current schema, the default partition spec and the default sort
order with their ids (earlier schemas would name dropped columns), which pyiceberg 0.12 parses
as metadata with no snapshot
(`test_a_writer_without_read_commits_with_pyiceberg_and_parses_the_answer`). Without
`properties`, pyiceberg's delete-after-commit reads as off (it reads the setting from the
answer), so dropping `metadata-log` deletes nothing on the client. A client left with the
reduced metadata builds its next commit on "no snapshot", which fails its requirement with 409;
a refresh needs `READ_TABLE`. The commit itself is unchanged: it lands or fails as before. The
load route still needs `READ_TABLE` and answers the whole metadata. **A failed requirement or
update follows the same rule**, decided by one helper, `CatalogService._may_see_state`, through
`_state_withheld`, which keeps the exception type and so the status:

- pyiceberg's requirement texts name the ref and the snapshot id found (or that the ref is
  missing), which would answer a probe of `main`'s head or of a `lakana-check-failed-*` tag; a
  non-reader gets `_CHANGED_SINCE_YOUR_METADATA` (409), worded for an SDK write that lost a race
  too (`test_a_failed_requirement_tells_a_writer_without_read_nothing_of_the_table`).
- `apply_updates`' texts print what they compared against: for a snapshot ref set to an unknown
  id, the id; for an added spec or sort order with a taken id, the stored one. (`remove-snapshots`
  with an unknown id used to list every snapshot with its manifest list and summary; it is now
  refused before that, below.) The two location confinements after it print the table's
  location and the storage root. A non-reader gets `_UPDATE_DOES_NOT_FIT` (422).
- `_NO_UNPUBLISHING` and `_NO_SIDE_DOOR` say whether the table has a current snapshot or is
  published. The load itself tells that to any `READ_TABLE` holder, so for these two the grant
  alone decides (`publication_only`).
- pyiceberg refuses to remove a property the table does not have, which next to the silent
  removal of one it has would tell which keys exist; for a non-reader, `commit_table` drops the
  absent keys from a `remove-properties` update first, so both succeed, as in the Iceberg reference
  implementation.

A bound task token on its own asset is a non-reader like any other, with one exception: a
**merge** into it. For a bound token whose asset is the target (`_bound_to_own_asset`),
`check_can_merge` checks `READ_TABLE` against the run principal's own grants with the token's
narrowing to its inputs removed (`replace(p, task_scope=None)`), after `WRITE_TABLE` has held the
token to its environment and its own asset (compared by parts). Only that narrowing is waived:
materialising the asset is the task's whole job and a merge cannot be done without comparing
against it. The principal itself must still hold `READ_TABLE`, so a task of a write-only
principal is refused exactly as that principal's personal token is
(`test_a_task_of_a_write_only_principal_may_not_merge`, core and server); otherwise the merge's
counts would tell such a task the asset's keys. The write guard's own-asset rule
(`WriteOperation.MERGE`) still confines the token to that one table, and every other table stays
refused. The row filter and column mask
refusal still runs against the principal the task acts for, so a task of a filtered or masked
principal cannot merge (`test_a_task_of_a_filtered_principal_may_not_merge_into_its_own_asset`,
core and server).

A **history write** (`CatalogService.history`, #253) has the same pre-check through
`check_can_history`, which shares `_check_can_compare` with `check_can_merge`: `WRITE_TABLE`, then
`READ_TABLE` (the bound-token own-asset exception included), `CREATE_TABLE` for a create, and the
row filter and column mask refusal, because it reads every open version and its counts tell what
it found. The guard sees it as `WriteOperation.HISTORY`, a materialising operation of its own (so
a break-glass event names it), never as `MERGE`. The run clock comes from the run context that
authentication or the worker set (`run_clock`); no request field can move it. A run writes a
table's history once: when the table's current snapshot carries the acting run context's task run
as `lakana.task-run-id` (the attempt stamp, which only the catalog sets), a write that would change
the table again is refused (`written_by_run`, `RUN_WROTE_MESSAGE`); one that changes nothing
returns nothing. A SQL task's write run (the query-run form, built only by the worker from
`QueryRun.task_run_id`) is marked too: `stamp_snapshots` sets `lakana.task-run-id` alone, without
`lakana.task-claim`, so a retried attempt of the same task run cannot open a second version, and
the mark never passes as a Python attempt's proof. Without a run context there is no stamp and no
such refusal. A history write never removes
a row it did not plan to: its staged snapshot must add exactly `versions_opened` rows net, so a
table whose open versions share a surrogate key (only a commit outside `CatalogService.history`
can make one) is refused after staging, with every staged file deleted (`stage_history`).

A Python asset's history write reaches the catalog over REST (`POST …/tables/{name}/history`,
`write_table_history`): the same `_governed_arrow_write` body controls as an append (size,
decode, the record of files read), then `CatalogService.history` with the server's
`max_write_rows`, `max_history_open_versions` and `max_history_open_bytes`, so the server holds
the open versions a SQL asset's write holds in the worker. Three bounds keep that from exhausting
the server (threat model, "Exhausting the API server's memory through history writes"):
`LAKANA_RUN__MAX_HISTORY_OPEN_VERSIONS` refuses from the manifests' counts before a version is
read; `LAKANA_RUN__MAX_HISTORY_OPEN_BYTES` counts the Arrow bytes batch by batch while they are
read, one data file after another (`_stream_batches`, never pyiceberg's parallel reader), and
refuses as soon as they pass it, writing nothing, so at most the cap plus one data file is held;
and the history slot, `LAKANA_APPEND__MAX_CONCURRENT_HISTORY` (1), bounds the writes that hold
versions at once (503 past it), taken after the request's authorization is checked and before its
body is read, so a refused request never holds it. The returning keys' ends (`read_last_ends`)
are folded to one row per key while read, with the byte cap as a backstop. A bound task token
writes history only into its own asset, and only as a reader of it would: pins
`test_it_writes_history_into_its_own_asset_which_it_may_not_read`,
`test_a_task_of_a_filtered_principal_may_not_write_history_into_its_own_asset`,
`test_a_task_of_a_write_only_principal_may_not_write_history`,
`test_a_task_of_a_reading_and_writing_principal_writes_history` (server).

**`lakana.*` table properties are reserved (#428).** No `commit_table` call, whoever sends it,
may set or remove a `lakana.*` key (`SetPropertiesUpdate`, `RemovePropertiesUpdate`;
`_reserved_property_in_commit`, `ValidationError` naming the key, checked before the table is
looked up, so a removal of a key the table does not have is refused alike and tells nothing). The
public `create_table` (which the Iceberg REST create route calls with its `properties`) refuses a `lakana.*` key in
`properties` too. Lakana writes its own properties only where it creates a table itself
(`_write_new_table` → `_prepare_table`, for `lakana.history-key`), which no request reaches with
caller-chosen properties. So "a history table keeps its key" holds against every writer. Pins:
`test_an_iceberg_commit_may_not_set_or_remove_a_lakana_property`,
`test_an_iceberg_commit_of_other_properties_keeps_the_history_key` (core),
`test_create_table_refuses_a_lakana_property` (core),
`test_a_commit_may_not_set_or_remove_a_lakana_property` (server).

**An Iceberg REST commit never removes snapshots** (`_NO_SNAPSHOT_REMOVAL`, 403 for every caller).
`commit_table` refuses `remove-snapshots`, and `remove-snapshot-ref` for a ref named
`lakana-check-failed-*` (`_is_maintenance_update` is the one definition of what that is), unless
the action is `MAINTAIN_TABLE` or the call is the internal rollback. It runs right after the
authorization and before the table is looked up, so the text depends on nothing in the table and
a caller without READ learns nothing from it. Without the rule a writer could expire the
snapshot a running task needs to set its table back (`written_snapshot_before`, the baseline of
a Python task) or the one an old failed-check tag keeps, and the set-back then fails with the
table keeping the rejected data. Expiry is `lakana table maintain`, which spares what running
tasks and kept tags need. Removing any other ref, a branch or tag of the user's, is still a
normal commit; `main` can be removed and then falls under the rule that no commit leaves a
table without a current snapshot.

**What else a commit over REST may not do** (all in the one
pre-lookup check `_refusal_before_lookup` unless noted, and all exempt for `internal_rollback`):

- **Set a ref named `lakana-check-failed-*`** (`_NO_FAILED_TAG_CHANGE`, 403). Moving the real tag
  off the failed snapshot frees it to expire at once; a new or moved prefix tag, or a branch under
  the prefix (which `old_failed_tags` does not count), would make the next `maintain` force-expire
  a snapshot of the caller's choice or keep a name for ever. `roll_back` is the one setter.
- **Remove schemas or partition specs** (`_NO_SCHEMA_OR_SPEC_REMOVAL`, 403). pyiceberg refuses
  only the current one. Removing the schema of a running task's baseline fails its set-back on
  `SetCurrentSchemaUpdate(schema_before)`, removing the schema of a failed snapshot ends
  `lakana check rows` with `CheckedSnapshotGoneError`, and a removed id leaves `known_schemas`, so
  `_SCHEMA_ID_TAKEN` would no longer stop its reuse.
- **Assign another UUID** (`_UUID_CANNOT_CHANGE`, 422, in the loop beside `SetLocationUpdate`,
  every caller). The set-back, the SQL write path and `maintain` all require `AssertTableUUID`,
  so a changed UUID would fail every later write and the set-back, with no READ needed.
  Assigning the table's own UUID changes nothing and is allowed.
- **Make an earlier partition spec or sort order the default without READ**: the rule of the next
  paragraph, for `SetDefaultSpecUpdate` and `SetDefaultSortOrderUpdate` (a partition field is
  named like its column, so a dropped column's name would leak).

`_EARLIER_SCHEMA_NEEDS_READ` is also what a holder of READ gets for a table it may not load now
(not published, or kept from a task, which includes a task token bound to no task): "ask for READ"
is then not the next step, but the text is the one fixed text and leaks nothing.

**`set-current-schema`, `set-default-spec` and `set-default-sort-order` to an earlier layout need
READ** (`_EARLIER_SCHEMA_NEEDS_READ`, 422). The reduced answer of a writer without READ carries the current schema, so making an
earlier schema current (schema ids are small sequential numbers) would show it with the names of
the columns dropped since. In `commit_table`'s pass over the updates, a `SetCurrentSchemaUpdate`
whose id is neither `-1` nor the id of an `AddSchemaUpdate` earlier in the same commit is refused
for a caller for whom `_may_see_state` is false, whether or not the id exists, with one fixed
text. Adding a schema and making it current stays open to a writer. The rollback
(`internal_rollback`) is exempt: it sets the table's schema back as the worker, who need not
read the table.

**A schema change may not reuse a schema id** (`_SCHEMA_ID_TAKEN`, every caller, 422).
pyiceberg's builder accepts an `AddSchemaUpdate` with an id the table has, and the
`SetCurrentSchemaUpdate(-1)` after it then finds the older schema of that id, which brings a
dropped column back. A non-reader's client, which sees only the current schema, picks exactly
such an id once the table evolved back to an earlier schema
(`test_a_writers_pyiceberg_schema_change_on_a_reused_schema_id_is_refused`).

**The same for a partition spec and a sort order** (`_SPEC_ID_TAKEN`, `_SORT_ORDER_ID_TAKEN`, every
caller, 422). pyiceberg accepts an `add-spec` or `add-sort-order` under a taken id when the
content is identical, so for a writer without READ success against failure would tell whether a
guess of an earlier spec (field names included) is right, and a hit would let it make that spec
the default again. Both are refused whatever the content, so the answer does not depend on it.
The refusal does tell a writer without READ that the id is taken, as it does for schema ids, and
nothing of the content; the count of specs and orders is not treated as protected.
A pyiceberg client that wants a spec the table already has sends `set-default-spec` alone (which
needs READ for an earlier one).

**The not-published state.** `Table.unpublished_run_id` is set by `roll_back` in the transaction
that moves the pointer and cleared by the next commit that gives the table a current snapshot. The
one refusal point is `CatalogService._require_published`, called from `load_table`, which the query
path and the Iceberg load both use (the platform answers 409 through `NotPublishedError`; the
Iceberg load answers 404 with the same text, as for a view). `lakana table show` and `list` show
`state` instead. No route reads a table as Arrow; both Arrow routes are writes, and a write
publishes. `test_no_new_catalog_method_builds_a_loaded_table_without_a_decision` (in
`test_tables.py`) enumerates the `CatalogService` methods that call `_to_loaded_table` and fails
when a new one appears, so that its author has to choose between a reader's path (calls
`_require_published`) and a writer's. Grants, row filters and column masks on the table are not
touched; `table delete` works.

**The one reader that is not refused.** `CatalogService.load_table_at_check(p, ref,
check_result_id=...)` loads a table to read it at the snapshot a stored check result recorded,
for showing a person the rows a check found. In this order:

1. It authorizes `READ_TABLE` on the name before it looks anything up, like `load_table`: a
   caller without the grant gets the permission error whether or not the table, the result or
   the snapshot exists, and whatever state the table is in.
2. **It refuses every principal with a run context, and every task token** (`CHECK_ROWS_NOT_FOR_A_TASK`,
   a permission error), in either form and before the result is looked up. A task-kind token
   (`PrincipalRef.task_scope` set) bound to no task, one minted by hand over REST, has no run
   context and is refused all the same: it is meant for automation, not for a person's reads. A `block` check keeps failing
   rows from everything downstream; a task that holds the read grant would get them here after
   all. The read is ad hoc by design.
3. It reads the check result **in the environment of the name** and decides at once whether
   the result is **bound** to the named table: it exists there, has a table id, and the live
   row of the name has that id (`row.id == result.table_id`, **by id only**; the result's
   `table_name` goes stale on a rename). Not bound is `CheckResultGoneError` with **one text
   that names only the table the caller named** (`check_result_gone_message`), whether the
   result is missing, of another environment, of another table, without a table, or of a table
   that was dropped and created again; or the name holds an artifact, which no check result is
   ever of (`test_artifact_refusals.py` classifies the method as hiding an artifact). A caller who may read table A and holds the id of a
   result of table B learns neither B's run, nor whether that result has a snapshot, nor that
   it exists. **No text before this point may name a run or a check.**
4. Bound, and the result names no snapshot: `NoCheckedSnapshotError`. From here on the result
   is the table's own and a text may name its run.
5. The row must be a managed table with metadata, else `CheckedSnapshotGoneError`.
6. It calls `_require_not_kept`. With step 2 no caller can meet that refusal today; the call
   stays so that the kept refusal does not depend on step 2.
7. The metadata must still hold the snapshot and the schema the snapshot names, else
   `CheckedSnapshotGoneError`. The columns are never guessed from the current schema.

It does **not** call `_require_published`, and it alone may leave that out: the refusal exists
because a table without a current snapshot would read as empty, and this read never shows the
current state. The table and the snapshot come from the stored result and never from the caller,
so only a snapshot that a check read can be reached; a snapshot of a build that failed before
its checks cannot. It returns a `LoadedAt`, which is deliberately not a `LoadedTable` (`ty`
rejects it where one is expected): the table's current metadata, the snapshot's id, and that
snapshot's columns (a rollback sets the schema back, so the current schema can lack a column the
snapshot's files have). `LoadedAt.data_files` lists the files of that snapshot and of no other,
under the same path checks as the current snapshot (`list_data_files(..., snapshot_id=...)`);
its `is_valid_path` is a required argument, and the pin below reports a call without one.
Row filters and column masks are resolved by the query path for the reader, by the table's id,
as for any read. `test_no_other_caller_reads_a_table_for_a_task` lists the method by name with
its reason (`_READS_WHAT_IS_NOT_PUBLISHED`) and pins every call of it outside core; a new caller
fails there. It has one caller, the worker's source resolution, described next.

**The query that shows the rows of a check.** A person looks at the rows a check
found through a query run of their own that is bound to the check result
(`QueryRun.check_result_id`, no foreign key). What a reviewer has to know:

- **One function sets the binding:** `lakana_core.runs.check_rows.submit_check_rows`. It
  authorizes the read of the run first (`authorize_run_read`: `RUN`, else `READ_ENVIRONMENT`,
  the rule of `RunService`) and `SUBMIT_QUERY` on the environment second, and only then looks
  at anything, so a caller without both gets the same refusal whether or not the run, the
  check or the project version exists. It refuses a task (a run context, or any task token, bound
  to a task or not) with `CHECK_ROWS_NOT_FOR_A_TASK`. It looks for the result **among the results of that
  run only**, by the check's name: the caller never passes a result's id. No result:
  `CheckNotInRunError` (a `NotFoundError`). A result without a checked snapshot:
  `NoCheckedSnapshotError`, with a reason only where the result, the kind of its table or its
  SQL says which it is. No readable entry for the check in the manifest of the run's project
  version: `CheckSqlGoneError` (a `ConflictError`). Right after the result's entry is found,
  and **before** `NoCheckedSnapshotError` or anything else derived from the SQL, it refuses a
  caller who may not read every table the check's SQL names (`PermissionDenied`,
  `CHECK_ROWS_NOT_EVERY_TABLE`, which names neither the tables nor their number). The names are
  read again from the SQL (`projects.checks.check_sql_references`), never from the manifest's
  `references`: the stored manifest is untrusted. SQL whose tables cannot be listed is treated
  as no entry at all. The worker authorizes the read of every table again, as for every query.
  The query run is `QUEUED`, submitted by the caller, has no task run, and its `sql_text` is
  `check_rows_sql_text` (a comment line naming the check), **never the check's SQL** (#588): the
  text reaches the caller through their own `QUERY_COMPLETED` events (no route returns a
  query's text). The worker reads the SQL by the run's `check_result_id`
  (`runs.check_rows.check_rows_sql`: the result in the run's environment, its run's project
  version, the same manifest entry the submit authorized; gone results and entries give
  `CHECK_RESULT_REMOVED` and `check_sql_gone_message`), in `pipeline._statement_of`, through the
  same core session every query run uses (no new route or side channel). A parse or guard
  refusal of that stored text fails the run with `CHECK_ROWS_SQL_REFUSED`, which quotes none of
  it; a syntax error re-raised by the rewrite does too. A failure whose message is the
  database's own text (`_engine_text`: an error document of a query child, other than the
  worker's own `UNCONVERTED_VALUE` and certificate wordings) gets
  `check_rows_query_failed_message(cause)` instead, and so does an unexpected error; Lakana's
  own texts (withheld column, policy, snapshot gone, stopped) stay. The rows stay under the
  caller's grants, row filters and column masks, as before. `DeployService.job_version` applies the same rule to the manifest's `checks`
  (`_visible_checks`): a check whose SQL names an unreadable table, or whose tables cannot be
  listed, loses `sql` and `references` and carries `hidden_references`, as an asset does; and
  since #560 a check's `sql` also needs the content gate ("Preview and Defined in").
  The reference targets of an asset's `model` name tables as well: `_visible_model` keeps only
  the targets the reader may read and counts the rest in the entry's `hidden_model_references`
  (`test_a_project_version_hides_model_references_the_reader_may_not_read`). At deploy, a
  reference target outside the project counts only if the deployer may read it, and a missing
  and an unreadable target get one text; when a run principal is bound, it must read every
  target the deployer resolved, and that refusal may name the target
  (`DeployService.resolve_model_references`).
  `test_only_the_rows_of_a_check_bind_a_query_run_to_a_check_result` (in
  `test_runs_check_rows.py`) enumerates every construction of a `QueryRun` in core, server and
  worker and fails when a new one appears or another one sets the field;
  `test_nothing_sets_the_binding_on_a_query_run_that_exists` fails on an assignment, an update
  or a request field of that name (it lists the two files that name the field in a statement
  and only read it: the worker's query path and the audit detail's key in `runs/store.py`).
  `QueryService.submit_query` has no parameter for it.
- **It is an ad-hoc run of its caller, not a run of a task.** `task_run_id` is `NULL`, so
  `pools.is_interactive` holds (the interactive pool, the caller's cap), the worker builds no
  run context for it (`_run_context`), and the sweep and the cancel route never ask
  `store.is_check_count` about it (both ask only for a run with a task run and without a
  token). It is **not** one of the two kinds of query run the worker inserts for a task, and
  the kept refusal's rule for a count (`kept._is_count`) cannot match it: that rule needs a
  run context, which this run does not have. Status, result and cancel follow the submitter
  rule of any query run.
- **The one place that reads a table that is not published** is
  `lakana_worker.pipeline._resolve_sources`, for a run with `check_result_id`. It reads the
  result once, in the run's environment, before any table; a result that is gone fails the
  query (`CHECK_RESULT_REMOVED`), it is never read as "no binding". A result is gone when
  its run was deleted, and also when its task was claimed again: `record_result` deletes and
  inserts, so the new attempt's result has a new id. The text names both and says to run the
  command again; the query run stores neither the run nor the check's name, so the command is
  named without arguments. For the source whose
  catalog row has the id the result names (**by id, never by name**) it calls
  `load_table_at_check` and lists the files and columns of that snapshot, under the same
  location and ownership checks as a current read; every other source goes through
  `load_table` exactly as before, so a second table the check joins is read as it is now and
  stays refused when it is not published. If no source has that id (the table was dropped and
  built again under the name), the query fails with the snapshot-gone text and nothing is
  read as it is now. The three refusals (`CheckedSnapshotGoneError`, `CheckResultGoneError`,
  `NoCheckedSnapshotError`) pass through `_resolve_sources_opaquely` like `NotPublishedError`
  and have the cause `not_found`; a caller without `READ_TABLE` on the table gets the opaque
  permission text first, as in any query. The snapshot recorded per table (`pins`) is the one
  that was read.
- **Which columns are shown: only those the table has now.** Row filters and column masks are
  resolved for the reader by the table's id, after the pin and for that source like for any
  other, and the rewrite applies them to the snapshot's files. But policies are set on the
  table **as it is now**: a mask can only be put on a column the current schema has. A column
  that only the checked snapshot has can be masked for nobody: the failed run added it and the
  rollback set the schema back; or a later run dropped or retyped it, and the mask that once
  covered it was revoked because it broke the reader's ordinary queries (a snapshot that a
  `keep` or `warn` failure left in the history stays readable this way). So **for every
  reader, the pinned source shows only the columns of the checked snapshot whose name, type
  and field id equal a column of the table's current schema**
  (`_columns_the_table_still_has`).
  Nothing is shown column-wise that the reader could not read in the table today. The rule
  does not look at the reader's policies on purpose: a rule that applied only to readers with
  a mask changed its answer when a stale mask was revoked. Types are compared as the worker
  spells them for the rewrite (the text of the Iceberg type), so a nested type is compared
  whole and a struct that gained a field is withheld. The field id tells two columns that
  were renamed into each other through the Iceberg catalog: names and types stay, and each
  now holds what the other held, so a mask on one would cover the wrong snapshot column.
  Lakana's own writes keep the id of a column they do not change (a replace, a replace or an
  append that adds a column: `test_lakanas_own_writes_keep_the_field_ids_of_unchanged_columns`),
  so a rebuild withholds nothing; a column that was dropped and added again has a new id and
  is withheld. Whether a column is required is not compared. The list reaches the
  database as the explicit column list of the one CTE that reads the files
  (`TableSource.declared_columns_only`; without it a reader with no policy would read the
  files with `*`). A table that is not published after a failed first build keeps the schema
  that build made, so all columns of its failed snapshot are shown. If the check's SQL names
  a withheld column, the query fails with `COLUMN_NOT_SHOWN`. That is told by the column the
  database's binding error says it could not find (`Referenced column "X"`, or, for a column
  written through a table alias, `<Kind> "alias" does not have a column named "X"`), compared
  without regard to case, never by a column it merely suggests; a failure worded otherwise keeps
  its own text. The error names
  a bare column and no table, so the text is given only when **no other source of the query
  has a column of that name** (compared without regard to case); otherwise the database's
  message stands. If no column is
  left, the query fails with `NO_COLUMN_LEFT`. Both have the cause `invalid_query`.
- **Files that lack a column (`pipeline._schema_mismatch_failure`), raw-zone reads.** An
  Iceberg read projects every file onto the schema it uses through DuckDB's field-id map
  (`v_<n>_schema`, `catalog.field_ids.read_fields`), so its files never lack a column and a
  binder error's candidates are the read's own columns. A raw-zone table's files are read by
  name, and a read under a row filter or a column mask selects **every declared column** in the
  one CTE over the files, so after one of them lacks a column every reader under any policy of
  the table fails, whichever column the policy names (the files of one glob differ, or the column is
  "not found" in the one file the read binds against). Both database texts list a file's
  columns, which may include one the caller may not see, so neither reaches the caller: the
  glob wording is replaced by a text naming the table(s) that declare the column, and the "not
  found" wording is too, for a table read through an explicit list. When the reader's own SQL,
  views expanded (`query_rewrite.named_columns`), names the column, either wording gives the same
  text (so file order does not matter): the database's first line with its `Candidate ...` lines
  cut (`_without_candidates`), plus a hint naming the projected tables that declare the column and
  saying their older files lack it. A "not found" for a table read with a plain `*` keeps the
  database's text. It only
  rewrites the message of a read that already failed. A field inside a nested column is read by
  name; `nested_fields.refuse_changed_nested_fields` refuses a read whose nested fields moved since
  a live file was written, and names no file. While no schema of the table has one of them elsewhere,
  nothing is read. Otherwise the live files decide: the schema in the header of the manifest that
  added a file; for a file a rewritten manifest carries over, the schema of the snapshot that added
  it, or, without that snapshot, the ids in its Parquet footer. Only files
  that the read has already checked to be the table's own are opened, at most 2,000 within 60
  seconds. A file about which nothing is found out is refused as well.
  A footer is written by whoever may write the table, so `catalog/footers.py` bounds it for reads
  (worker) and commits (server) alike: 16 MiB and 100,000 schema elements each, counted before it is
  parsed; 512 MiB for all of one read or commit and 16 MiB of them in memory at a time; names of
  1,000 characters, 64 levels and 50,000 fields inside nested columns. One thread parses those above
  256 KiB and gives the memory back after each, another the smaller ones, which so never wait in
  line behind a large one; each is reduced to its facts at once. A footer at the limits takes about
  350 MB while it is parsed. In a footer that is read, a field id used twice or that is no number
  refuses the file.
  A name with a character that Avro does not allow (`my-city`) can stand in a file as it is or
  replaced (`my_x2Dcity`), depending on the writer. For a table that has or had such a name in a
  nested column of the read, `nested_fields.written_names` reads the footer of every live file under
  the same limits and matches the names by field id. Writers differ: Iceberg's Java library replaces
  more than pyiceberg (`co₂` becomes `co_x2082`) and by 16-bit units, and what counts as a letter
  depends on the Unicode version. So `footers.written_form` gives one form to every spelling a writer
  may have, and two different names have the same form only if one of them is special, that is, not
  its own form; its table is then read by the names in the footers. A file may call a field only by
  its own name or, when the field has or had a special name, by a spelling with the same form; the
  finished type is limited to 1 MiB, known before it is built. The
  query process then gets all written names in the column's type, and `TableSource.restored` gives
  each field its own name back before any row filter or mask. Those names are quoted
  (`field_ids._quoted`), as they come from the files. The read is refused when a file has no id for
  such a field, has it elsewhere, or when one name is two fields' in different files.
  A write must not drop values either. pyiceberg converts what is inside a list or map by name when
  its elements or values are not structs, and gives NULL for a name it does not find; it also gives an
  empty list of structs, or an empty map with struct values, for a NULL one. `catalog/keep_values.py`
  replaces its converter in the process with a subclass that builds such a list or map by field id and
  keeps the NULL, when `lakana_core.catalog` is imported; if that has no effect, the import fails and
  nothing starts. It refuses to copy rows of a file in which a field of the table is inside another
  field than in the table, is a column of its own instead or the reverse, or in which one field id is
  used twice. `refuse_same_names` refuses a write when two columns would get the same name in the file,
  or two fields inside a column would and one of them is replaced there; inside a column the case of A
  to Z makes no difference.
  `check_added_files_have_field_ids` refuses a client's commit whose files do not have the nested
  fields where the schema of the snapshot that adds them, and the one in their manifest's header,
  have them. It looks at this in the footer it reads for the field ids anyway, for every table.
  A field id that is a column of its own in the table's schemas must not be inside another field in the
  file, nor the reverse, also when the table has no nested column (`_Expectations.levels`).
  Whoever commits chooses those schemas, so `_Expectations` keeps only their nested fields, each
  different set once, and refuses a commit before it would keep more than `MAX_LAYOUTS` (100) sets or
  `MAX_LAYOUT_FIELDS` (100,000) fields, or read a header above `MAX_HEADER_LENGTH` (10 MiB). Schemas
  without nested columns, or with the same nested fields, don't count. Headers above 256 KiB, and
  files to be compared with more than two sets, take their turn in the thread for large footers. The
  commit's 60 seconds are looked at between two schemas and while waiting for a long header.
- **A failed read of a check's snapshot looks again (`pipeline._snapshot_gone_after_failure`).**
  Maintenance may remove the snapshot between resolution and read. After a failure that
  is not a worker stop, the run asks `_resolve_sources` again with the caller's own rights
  (READ_TABLE is authorized first, so a caller without it keeps the original text), and only a
  `CheckedSnapshotGoneError` replaces the message; any other outcome leaves it. It is skipped
  while the worker stops (the outcome is rolled back then). It never re-runs the query. The
  second look re-lists the manifests, which doubles the time to fail while storage is down.
- **A column that a policy reads must be the same column in the snapshot and in the table.**
  Policies are written for the table as it is now, bind to its columns by name only, and the
  pinned source is an older snapshot. So for the pinned source, every top-level column that
  a row filter of the reader reads, and every column that the expression of an applied mask
  reads (`policy.expressions.columns_of`, the leftmost part of a dotted name, compared
  without regard to case as the database does), must exist in the checked snapshot's schema
  and in the table's current schema **with the same field id**. Otherwise the read is refused
  before the query runs, with `POLICY_NEEDS_A_COLUMN` (cause `invalid_query`), naming the
  first such column by name. The reason: a column added or dropped since is missing on one
  side, and a column that was dropped and added again under its name, or renamed into
  another through the Iceberg catalog, holds other data under the old name, so the filter
  would pass the wrong rows and the mask would be built from the wrong values without any
  error. **A policy is never left out to make the read work.** One thing is skipped, because
  it protects nothing: **a column mask whose column is not among the shown columns** (added
  after the snapshot, or withheld), where the rewrite's refusal of an unknown mask column
  would block the read for no gain; its expression is then not looked at. A mask that differs
  from a shown column only in case is not skipped (it is meant for that column; the rewrite
  refuses). All of this is done where the worker builds the pinned `TableSource`; the rewrite
  is unchanged, and an ordinary query is untouched: a mask on a column the table lacks fails
  it as before.
- **A failed query is not diagnosed through its views.** For an ordinary query that read a
  view and failed with a validation error, `_diagnose_views` plans each view again to say
  which one broke. That planning reads every table **as it is now**, so for a bound run it
  would blame a view for a table that is not published (and quote the not-published text,
  which names `lakana check rows`, the command that is running). `_run_one` skips it when
  `run.check_result_id` is set; the query's own error stands.
- **The audit trail tells this read from an ordinary query.** The `QUERY_COMPLETED` event of
  a query run has the detail `sql_text`, `tables_touched`, `row_count`, `status`. For a run
  with `check_result_id` it has one more key, **`check_result_id`** (the id as text): the
  read reached a table that is not published, or a state that was set back, which an ordinary
  query naming the same table cannot. The key is absent, not `null`, for every other run, so
  their events are unchanged. A preview of a table (a run with `preview_table_id`, set only by
  `lakana_core.catalog.preview.submit_preview`) has the key **`preview`** (`true`) instead,
  absent for every other run in the same way. One builder,
  `lakana_core.runs.store.query_completed_detail`, serves the three writers of the event (the
  worker's `_run_one`, its `_refuse`, and `record_query_completed` for the sweep and a cancel of
  a lost run). The run and the check are found from the id in `check_results` while the result
  exists.
- **A name that leads nowhere.** When the name the result stores for its table is not found
  (renamed or dropped), the query fails with the snapshot-gone text instead of an opaque "not
  found". `load_table_row` asks for the read grant on the name before it looks the name up,
  so a reader without it still gets the opaque permission text; the name only chooses the
  text and never decides which table is read at the snapshot.

**The tag of a failed check and its removal.** `CatalogService.maintain` (action
`MAINTAIN_TABLE`) removes every ref whose name starts with `FAILED_SNAPSHOT_TAG_PREFIX`
(`lakana-check-failed-`) when the snapshot it names is more than seven days old, and expires that
snapshot in the same commit, whatever the retention settings say, unless another ref names it or a
remaining ref has it as an ancestor. The prefix decides, not who created the tag. No commit over REST can set a ref with
the prefix, so only the rollback makes one; a tag that an earlier release let a user make by
hand is removed too, and a user's snapshot kept only by such a tag goes with it. No other ref, `main`
included, is ever removed by maintenance. The commit skips the protected-environment guard only
structurally, as above: `_is_maintenance_update` accepts snapshot expiry and the removal of a ref
with the prefix, and the commit route of the Iceberg REST catalog passes no action
(`test_commit_route_has_no_action.py` pins it), so a client of that catalog cannot reach this
exemption; `commit_table` also refuses such updates outside maintenance (above). Once the snapshot is gone, `load_table_at_check` answers `CheckedSnapshotGoneError`:
this is the usual way the rows of a block check stop being readable. A table that is dropped,
renamed or built again ends it too.

**The kept note on the read path (M5d-a2).** A table that failed a `keep` check carries
`Table.kept_run_id`. `CatalogService._require_not_kept`, called from `load_table` right after
`_require_published` (so after the read grant: a principal without it gets the permission error
and learns nothing about the note), refuses with `KeptAfterCheckError` (409 on the platform API,
404 on the Iceberg load, passed through `_resolve_sources_opaquely` like `NotPublishedError`;
permanent for a task) when the reader is a task, that is when its principal has a run context in
either form or authenticated with a task token bound to no task (no run, so no
standing, refused outright), and has no standing (`lakana_core.runs.kept.task_may_read`):

- **Only a run of the project that builds the table has standing:** the table is an asset of the
  manifest of the run's project version (`Run.job_version_id`). Another project's check of the table
  may be weaker than the check that failed, so neither its `source_check` task for the table nor
  anything below that task reads. With a `block` or `keep` check that task fails, its real
  failures first and then the refusal as its message; with only `warn` checks it succeeds, and
  its reader is refused one task later, with the refusal as its own message. A run of
  another environment has no standing either, whatever its assets are called.
- In such a run a task reads when (a) its own asset is the table (the check task of the kept
  table, a check phase, the rebuild), or (b) a task of the run whose asset is the table is among
  its upstreams, directly or through `upstream_json`: the scheduler makes a task ready only when
  every upstream succeeded, so the table's checks passed in that run or it was rebuilt and
  checked. "The run has a task for the table" is not enough: a sibling could run before it.
  `RunService._create` therefore also lists every selected asset, a kept table that the run
  rebuilds included, among the upstreams of the selected assets that read it through
  unselected views (`view_readers`).
- (c) **The count of a check reads** in such a run without (a) or (b): a count builds nothing,
  and two tables whose checks read each other would otherwise lock each other for good. A count
  is told by its query run, re-read from the database: the run context is the query-run form,
  the run is that task's, was submitted without a token and is a count by `store.is_check_count`
  (no write mode, no target, not bound as the task's write): the one definition, shared with
  the cancel route and the sweep.
  The worker inserts exactly two kinds of query run for a task without a token, a SQL task's
  write run (it has a target) and a check's count; a Python task's reads come with the claim
  form. Never give a read run of a task another purpose without revisiting this. The query
  that shows a person the rows of a check (`QueryRun.check_result_id`, above) is no third
  kind: it has no task run and no run context, and is an ad-hoc run of its caller.

A reader without a run context and without a task token is never refused (the table keeps the data
so that people can look at it); an unbound task token minted over REST is a task with no run and is
refused. The note is a guard for pipelines,
not an access control, and grants still decide who reads. The run context is not re-checked for
being live here, because it only narrows what its principal may read. A table without a note
costs no statement; a kept one costs a task two reads (its task run with the run and the
manifest; the tasks of its run) and the worker's form a third (the query run) and, for a count,
a fourth (whether the task's write is that run, in `is_check_count`) when neither (a) nor (b)
holds. Run writers cannot keep the table again while a run that passed its checks is
still reading it: one run per repository and environment is active at a time, and deploy
ownership gives a table one repository.

**What the refusal shows, and to whom.** The refusal in full (text K4) is the message of the
refused query run and of the task that read; it names the kept table, a check of the project
that builds it and that project's run id. A viewer of another project's run therefore learns
those three, as the not-published message already tells them a check name and a run id; the
table's name is in their own SQL. A check result's `error` for this refusal is `ERROR_KEPT`
and names none of them. A `keep` check that could not run because of this refusal sets no note
on its own table (the worker tells it by the type of what failed the count, in the claim that
counted), so that notes do not spread through checks. The exception is a table that
carries a note already: its rebuild replaced the data the note names, so the note moves to the
new run with `kept_unchecked` set, and readers stay refused.

The stack is the history of the table's verdicts, newest last: a new note, a clear and a passing
write on a table with a history each push the state they replace (`_pushed`; an older entry for the
same snapshot goes, so the newest verdict on a snapshot is the one found). Every state is a verdict
on a snapshot (`Table.kept_snapshot_id`, `snapshot_id` of an entry). A set-back (`restore_kept`, in
the transaction of the set-back) to a snapshot T acts when the row's verdict is not about T, whoever
set it, because another run's check may have judged and cleared the data the set-back removes:
it puts back the newest entry for T (mark or "no mark") and drops the entries above it, which
describe data newer than T. Readers are let in again only when that entry is "no note": the data
had passed its checks, or had none, as a verdict on that very snapshot. With no entry for T (a row
from before migration `0031`, history that ran out of `KEPT_EARLIER_LIMIT`, an entry that cannot be
read, a `-1` or `NULL` snapshot) the table fails closed: it gets a mark that says its checks are not
known (`Table.kept_unknown`, migration `0032`), naming the run and task run that were set back,
with its own state and refusal texts. It refuses readers like every mark and is cleared by the next
passing checks like every mark (`_clear_row` pushes it as an entry with `unknown`). A table with no
mark that never had a verdict (`kept_snapshot_id` is `NULL`) is left alone: no check judged it, and
a plain `block` rollback of a never-marked table must not mark it. A table that has a mark which
names another run or task run keeps it (another run's mark is about other data), unless that
mark is the verdict on the data being removed (below), and a first build
keeps the mark it has. The restore and the set-back are one transaction, so a set-back that fails
leaves the row as it was. The writing task's own clear runs inside `record_attempt`'s
`in_transaction`, so a task whose success is not recorded has not cleared the note and cannot be
set back to data that carried one.

**What a wrong "no mark" would cost, and where it can still happen.** A reader let in sees data
that failed its checks, so each path to "no mark" has to be a verdict on the snapshot the table
holds. The paths are:

- a clear (a passing check judged a snapshot, recorded as the verdict);
- a passing write on a table with a history (`record_clean_in_attempt`; also when the mark was
  already cleared by another run, since its own passing checks back it);
- a restore of a "no mark" entry for exactly the snapshot the table goes back to (an entry is the
  row's own state when it was pushed, and the newest verdict on a snapshot replaces older ones);
- a set-back to a snapshot the unmarked row is already a verdict on (`kept_snapshot_id == T`,
  nothing changes);
- a set-back of a never-judged unmarked row (`kept_snapshot_id` is `NULL`, nothing changes). That
  row can hold data whose `keep` checks did not pass without any mark: a rebuild whose every check
  was refused a kept table of another project and whose own table carried no mark sets
  none, and `note_kept` pushes, for such a row, the unmarked state of the snapshot before the
  write (no check judged it). The set-back gives back exactly the state readers had before the
  write, so nothing regresses; marking every such table on every failed `block` check would refuse the previous good
  data of every table that was never kept.

A write whose checks record no single judged snapshot leaves the verdict at an older snapshot, so
a later set-back to that write finds no entry and marks the checks unknown: a refusal that clears
itself with the next passing run, never a wrong "no mark". That is the accepted price of failing
closed. A clean record never claims a snapshot no check judged, and never overrides a failing
verdict that the stack holds for the snapshot it judged (a phase that counted before that verdict
cannot show that its own is newer). A set-back also acts on a mark
that names another run when that mark is the verdict on the data being removed
(`kept_snapshot_id == snapshot_after`: writers set back in the reverse order of their writes); a
mark that is a verdict on other data stays. A clear is tied to the note its checks began with
(`KeptSeen`, checked under the row lock in `_clear_row`), so a note another run sets while the
counts run is never removed by it.

`test_every_public_catalog_method_is_placed` (`test_catalog_kept.py`) reads the public methods of
`CatalogService` from the class: each either goes through the refusal or is listed with the
reason why a task gets no kept data from it, and a new one fails the test until it is placed.
`test_no_other_caller_reads_a_table_for_a_task` pins the callers of the refused read (the Iceberg
load, the query path, and the query path's read at the snapshot of a check), each with what it
is, and the modules outside core that read Iceberg metadata themselves. An `EXTERNAL` table is read without
`load_table` and never carries the note: only a task that built a table sets one.

**The written stamp.** For a SQL task whose asset has checks, `ProtectedWriteGuard.record_pending`
stamps the task run *written* (table, snapshot before, snapshot after, `publishes`) in the same
statement and transaction as the fence's check and the evidence of the commit, so the record and
the pointer swap land together or not at all. A write holds the task's row `FOR SHARE` from its
fence to its commit; a reclaim locks the task's row first (`FOR UPDATE`) and then judges the
evidence with new statements, which is why a commit that lands while a reclaim waits stops the
reclaim (`test_a_commit_that_lands_while_the_reclaim_waits_for_the_task_stops_the_retry`). A
rollback that lands clears the stamp in its own transaction.

**Every ender, the rule for a written, unchecked task**. A task whose asset has checks
and whose write is in the table (stamped, or its current write run shows the evidence, which
outlives the stamp) *awaits its checks* (`store.awaiting_checks`, one definition). Until a worker
records the verdict:

- the leader's tick (`_apply_task`) puts it back to `pending` uncounted on a lost lease, its
  attempt `lost`; no other reclaim statement may match it;
- `record_attempt` does not end it `succeeded` (that would let downstream build on unchecked data)
  nor `failed` (it cannot run out of attempts) on a retryable outcome, a drain, a timeout or a
  cancel that is not the run's; the next claim runs the checks only;
- the memory stop (`record_attempt(stopped=...)`) puts it back the same way;
- the sweep of lost query runs ends a count `FAILED`, never `SUCCEEDED`.

Only `lakana runs cancel` and the bound on check claims (below) end such a task otherwise. A
worker that claims a task whose results
record a landed rollback ends it failed from them, without building and without checking
(`task_checks.before_build`).

**What is not defended.**

- **Readers between the write and the rollback** see the failing data, for as long as the checks
  take. Only writing where readers do not look and publishing after the checks would prevent it
  (issue #98).
- **A task lost after it may have written, in a cancelled run or on its last attempt** is not ended
  by the scheduler, nor is a waiting task of a cancelled run whose table may hold unchecked rows
  (it awaits its checks, or has checks, a baseline and no stamp): it goes back to `ready` with
  `task_runs.setting_back`, uncounted, and the claim
  after it (`worker.task_checks.set_back_only`) builds and checks nothing and only sets the table
  back (the same `roll_back` call). The write guard lets that one commit pass a cancel request
  (see the guard, above). A set-back claim that is lost is put back at most
  `MAX_SET_BACK_CLAIMS` times (`task_runs.set_back_claims`); then the task ends with
  `SET_BACK_LOST` and the table keeps what it holds. A zombie of the old claim fails on the claim
  counter. The sentences are in `lakana_core.runs.checks`, the wait sentence in
  `lakana_core.runs.waiting`.
- **A worker lost in every check phase** is claimed again once per lease, and **a check phase
  that cannot start** (the manifest's version; a run's principal whose row no longer exists, or a
  run without one) is tried again with the task's backoff (capped at 600 s), each up to a bound
  (#99): `tasks._take` counts a claim of a task that already awaits its checks in
  `task_runs.check_claims`, and at `MAX_CHECK_CLAIMS` (5, `lakana_core.runs.checks`) the
  scheduler tick sends the task to set its table back instead (the lost-lease reclaim, or a
  waiting task without waiting out its backoff), with `CHECKS_UNFINISHED_MESSAGE` and the code
  `checks_unfinished` stored for `set_back_only`, and logs `checks_unfinished`. Both statements
  require the bound in their `WHERE` (`store._checks_unfinished`). A cancel wins over the bound.
  The set-back claim runs no check, so a check that kills its worker does not stop it, and it is
  bounded by `MAX_SET_BACK_CLAIMS` as any set-back. It reads the phase with
  `_read_phase(set_back=True)`, which skips the manifest, so a manifest version the claiming
  worker cannot read does not stop it. A drain of a check-only claim gives its check claim back
  (`record_attempt`, as for `set_back_claims`), and a lost set-back claim that is put back keeps a
  stored `checks_unfinished` reason (`_apply_task`), so the run is still announced as such.
  **Not defended:** a run whose principal row is gone cannot be set back (the rollback is that
  principal's write); the task ends with `set_back_failed_message` and the table keeps the
  unchecked rows. A deactivated principal is not this case: the phase starts, every check is
  `errored` and the table is set back.
- **A Python asset:** a rollback undoes only the task run's own chain of writes (baseline to tip);
  anything by someone else gives `changed_since` and leaves the table, also with this run's rows in
  it. Between a failed attempt and the next the table holds unchecked data; a table that cannot be
  set back keeps it, and so does a Python asset **without checks** after a lost worker (it records
  no baseline). A Python asset with checks, lost after its last attempt's write, is set back by
  the next claim (above). An asset that writes its own
  table through `client.tables.append` or an Iceberg commit is recognised as the writer:
  `CatalogService.commit_table` notes such a commit itself (`ProtectedWriteGuard.note_own_commit`)
  when it is not maintenance, not the rollback, nothing is noted for the target yet, the request
  carries the claim form and **no write fence** (a note under a fence would make `_hold_fence`
  write `rows_written`, which a reclaim reads as "committed"), and the commit adds a snapshot that
  becomes the head; a `set-snapshot-ref` to an existing snapshot is not the task's own. A zero-row
  first build followed by someone else dropping and re-creating the table cannot
  be told apart from the run's own.
- **A check proves what its SQL says** and, being counted, never raises an error that only its
  select list would.

## The authorization seam

A `Principal` model and an `AuthorizationService` interface exist **from M1**, with M1
shipping only a single bootstrap admin and an allow-all implementation behind that
interface. **M3b replaced the implementation; it did not insert new call sites.** The
call sites — every core operation taking a resolved principal — were load-bearing
architecture from the start, so that real authorization in M3b was swapping one
implementation for another, not retrofitting checks into code that never expected them.
`GrantAuthorization` (`lakana_core.grants.authorization`), backed by persisted grants on
hierarchical securables, five role templates, and task-token scope narrowing, runs at
every production call site in `lakana-server` and `lakana-worker`, including the worker's own
query-execution path. `AllowAllAuthorization` still exists — it remains correct for
bootstrapping (before any grant can exist to authorize it, see `lakana_core.bootstrap`) and
for tests that don't exercise authorization.

**Task-token scope narrowing reaches the worker's query-execution path, not just
submission.** `lakana_worker.pipeline.run_one` resolves the run's `task_token_id` (stamped
by `QueryService.submit_query` from `PrincipalRef.task_scope.token_id`) into a fresh
`TaskScope` via `_task_scope_for_run` before building the `PrincipalRef` it authorizes
each referenced table against, so `GrantAuthorization` sees the same narrowing at
table-resolution time that it already saw at submission — a token's declared asset scope
is never checked once and then forgotten. `_task_scope_for_run` and
`TaskTokenService.verify` share one implementation,
`lakana_core.identity.task_tokens.resolve_task_token_scope`, so the two can never drift
apart; `_task_scope_for_run` additionally passes `expected_principal_id=run.principal_id`,
since `QueryRun.task_token_id` has no foreign key and nothing else stops a token row's
`principal_id` from later pointing at a different principal than the one the run was
actually submitted under. A run whose token is missing, revoked, or expired, whose
principal has since been deactivated, or whose minting personal token no longer works
(`source_pat_id`, see "Scope of the rule"), fails with `"Task token no longer valid."` before
any parsing. `QueryService.get_query_run` additionally scopes a task-token caller's reads
to runs submitted with that same token, so one token cannot read a run its principal
submitted through a PAT or a different token. Every audit event this failure path
produces is recorded before the transaction commits once, never in a second, separate
transaction.

**Scope narrowing covers namespace- and environment-scoped actions, not only table
reads.** `GrantAuthorization._check_task_scope` enforces three rules, in order, every time
a task-token-authenticated principal is checked:
- **An action allow-list.** `TASK_TOKEN_ACTIONS` (`grants/authorization.py`) is the *only*
  set of actions a task token may ever perform: `READ_ENVIRONMENT`, `READ_NAMESPACE`,
  `READ_TABLE`, `SUBMIT_QUERY`, `CREATE_TABLE`, `WRITE_TABLE`, `DROP_TABLE`. Anything else —
  including the three actions that work only with the `ADMIN` role (`MANAGE_GRANT`,
  `MANAGE_TOKEN`, `MANAGE_GROUP`), `MINT_TASK_TOKEN`, and every other namespace/environment mutation
  (`DROP_NAMESPACE`, `CREATE_NAMESPACE`, `MANAGE_NAMESPACE`, `MANAGE_SECRET`, ...) — is
  refused with `PermissionDenied("Task tokens may not <ACTION>.")` before the environment or
  asset-scope checks even run, regardless of what the token's own principal could otherwise
  do via its non-task-token grants. `MAINTAIN_TABLE` (M5a) is deliberately not in it —
  expiring snapshots and deleting files is not something an unattended task may do until
  M5d decides otherwise. `DEPLOY` and `MANAGE_REPOSITORY` (M5b) are not in it either: a
  deploy changes what prod runs, and registering a repository chooses which hosts the worker
  fetches from. `MANAGE_PACKAGE_INDEX` (M5c2c) is not in it either: registering a package index
  chooses which hosts a build contacts with a credential. `RUN` (M5c1) is not in it either: starting a run executes deployed code as the
  deployment's run principal, which an unattended task must not trigger.
- **Namespace coverage.** A `NAMESPACE`-kind securable must be covered by some declared
  asset-scope pattern: a `ns.*` pattern covers `ns` and everything nested under it; a
  table-shaped pattern (`ns.table`) covers `ns` itself, so a token scoped to one specific
  table can still navigate to (read) its containing namespace; a bare namespace pattern
  with no table and no wildcard (`ns`) is also accepted and covers `ns` the same way. This
  coverage is not specific to `READ_NAMESPACE` — `_check_task_scope` applies it to *every*
  `TASK_TOKEN_ACTIONS` member checked against a `NAMESPACE`-kind securable, which includes
  `READ_TABLE`: `CatalogService.list_tables` authorizes `Action.READ_TABLE` at namespace
  scope, so a bare `ns` pattern or a table-shaped `ns.table` pattern equally covers that call,
  which returns every table *name* in `ns` (the Iceberg REST route that lists tables returns that
  list as it is). The platform route `GET .../tables` then keeps only what the caller may read
  (`CatalogService.can_read_table`: tables, views, external tables and artifacts alike), so a task
  token sees there only the names its scope covers; it once failed
  with a 403 that named the first object outside the scope. Loading any table's data or schema is a separate, later
  `TABLE`-kind check against the same patterns, which a bare `ns` pattern never satisfies
  and a table-shaped `ns.table` pattern satisfies only for that one named table. A namespace
  outside every pattern's coverage is refused with `PermissionDenied("...'s task token does
  not declare namespace '<ns>'.")`. This matcher (`_matches_namespace_pattern`) inherits the
  same dotted-display-form ambiguity as the table matcher it sits beside — a namespace
  component containing a literal `.` can make two different namespaces compare equal.
  New names can no longer contain a `.`, so the ambiguity can only arise from a
  namespace or table created before that rule; those are deprecated (see
  `docs/agent/conventions.md`, "Names").
- **The existing table asset-pattern check**, unchanged, for `TABLE`-kind securables.

A token the worker mints for one Python task attempt is **bound** (M5c2a) and narrower still:
no `DROP_TABLE`; `READ_TABLE` only on the asset's declared inputs, the tables of its training and
scoring sets, and the tables behind an input that is a view; `CREATE_TABLE` and `WRITE_TABLE` only on the asset's own table or artifact, whether
or not the environment is protected (a token belongs to one environment); no table listing. It
keeps `READ_ENVIRONMENT`, so it can read the deploys and runs of its environment. Its inputs are
read from the project version manifest on every request, never from the token's `asset_scope` strings. Tables are compared as tuples of parts,
and a manifest name that does not split into a valid namespace and table matches nothing. A
training set's tables (its spine and each feature table) are the entry's `training_sets`, which
the deploy resolved and recorded; they are read all or nothing (`entry_training_sets`): a
`training_sets` that is not exactly the recorded shape refuses the mint as a tampered manifest
(the attempt fails with `code_changed`) and makes a running token invalid at once, so it never
widens the scope.

**A bound token's lifetime, and what the worker believes (M5c2a,
`lakana_worker.python_tasks`).** The worker mints the token right before the process starts
(after the venv build, so no token waits on a build), for the asset timeout plus
`LAKANA_RUN__KILL_GRACE` plus 60 s. If `LAKANA_TASK_TOKENS__MAX_TTL_SECONDS` is below that, the
attempt fails permanently before anything is started, naming both values: a token that cannot
outlive its task is never minted (the worker also warns at startup when the cap is below what
the default timeout needs). It reaches
the harness on stdin only and is revoked (`revoke_for_task`) on every path out of the attempt:
success, failure, timeout, cancel, lost lease, drain, and an unexpected error in the worker. A
revoke that fails is logged with the key id and is harmless, because the token is valid only
while its task run is `running` with that claim. Neither the minted object nor the token string
is ever logged, and the process's output is redacted before it reaches the task log. The
process's result record is untrusted: a `succeeded` record counts only if the worker, reading
in-process, finds the target table present and changed, and a cancel, a drain or a lost lease is consulted
before a failure record, so the 401 a cancelled or reclaimed attempt gets is never recorded as
a permanent failure. A reclaimed attempt records nothing: recording stays conditional on lease
owner and claim counter, as in M5c1. The per-attempt directory (unpacked code, `HOME`, `TMPDIR`,
the result file) is private (0700), lives under a private parent, and is removed with
`remove_private_tree` once the process is dead.

**Navigation is broader than either check above by itself.** `CatalogService.list_namespaces`
authorizes `Action.READ_NAMESPACE` at *environment* scope, an `ENVIRONMENT`-kind securable
`_check_task_scope` never narrows by asset-scope pattern once the environment itself matches
— so over the Iceberg REST route a task token can list every namespace *name* in its declared
environment regardless of its asset scope, and (per the namespace-coverage bullet above) every table *name* in whatever
namespaces its patterns cover. Neither listing lets it load a table outside its declared
asset scope; that refusal is unchanged. The platform route `GET .../namespaces` gives properties too,
so `CatalogService.list_namespace_page` asks `READ_NAMESPACE` on each namespace in one `permits_each`
batch and leaves the refused ones out before the page is cut (pin:
`test_a_token_lists_only_the_namespaces_its_scope_covers`).

`MINT_TASK_TOKEN` needs the `ADMIN` role only to mint for another principal (M5c2a): a
holder mints task tokens only for itself; minting for another principal needs the `ADMIN` role at
instance scope (`lakana_core.grants.admin.holds_instance_admin`), and a refusal is audited as
`AUTHORIZATION_DENIED` with `reason: not_self`. Revoking over REST follows the same rule: a holder revokes only a token minted for itself; another principal's token, or a bound token a worker minted for a task, needs `ADMIN`, and the refusal is identical for an unknown key id. The three actions `MANAGE_GRANT`,
`MANAGE_TOKEN` and `MANAGE_GROUP` have their own rule, below.

**The three actions that need the `ADMIN` role (M5c2c).** Every operation guarded by
`MANAGE_GRANT`, `MANAGE_GROUP` or `MANAGE_TOKEN` goes through
`lakana_core.grants.admin.authorize_admin_only`, which asks the authorization service for the
action at instance scope and then requires `holds_instance_admin`. No role other than `ADMIN`
carries any of the three, and a grant below instance scope never satisfied these checks.
- **A refusal** is `PermissionDenied` with `admin_only_message`, audited as
  `AUTHORIZATION_DENIED` with `reason: not_instance_admin`, through the denial limiter
  (`AuditingAuthorization.record_denial`; a bare `GrantAuthorization` refuses without an audit
  row, as for every denial).
- **Granting them.** `GrantService.grant` refuses a single-action grant of the three at any
  scope, with a `ValidationError` (422) that says to grant the `ADMIN` role instead. An existing
  one is kept, has no effect, is named in one WARNING at server start
  (`ineffective_grants_warning(session)`: how many, at most twenty with id, action and subject,
  the `grant create` command for the kind of subject that occurs, and who must act now). The
  `lakana grant list` table shows the marker `no effect` in a `note` column with one explaining
  line under the table, followed by the command that revokes each marked grant with its whole id
  (the first five, then a count; a narrow table may still leave `id` out when subjects are ids); `--output json`, the SDK and REST
  (`GrantOut.note`) carry the full
  sentence `no effect: <ACTION> needs the ADMIN role`. Nothing is deleted on upgrade.
- **The bootstrap is the one exemption.** `AllowAllAuthorization` asks for no role: it creates
  the first administrator before one exists. Nothing else in `packages/*/src` constructs one,
  which a test pins.
- **A minted bootstrap token never reaches a log (#208).** When `bootstrap_if_needed` has to
  create the first administrator and no key id was supplied, it writes the token to
  `LAKANA_BOOTSTRAP__TOKEN_FILE` (`write_token_file`: `O_CREAT | O_EXCL | O_NOFOLLOW`, mode 0600
  whatever the umask, `fsync`ed, the file removed again if the commit fails) and the server
  logs, at WARNING, only the administrator's name, the key id and the path. The setting has no
  default (the server has no data directory of its own); unset in that case, start-up fails
  naming it, before any state changes. An existing file or symlink at the path is refused, not
  overwritten. A supplied key id already used by some PAT (a revoked one keeps its key id)
  fails start-up with `ConflictError`; no random token is invented. The supplied-credential
  path is unchanged: DEBUG, no token, no file. Audit of other token sources: PAT issue/mint
  returns the token once in the HTTP response only, task tokens go to the child's stdin, and
  `PatService`, `TaskTokenService` and the auth paths log no token; a test pins that the
  bootstrap emits no `lakana_pat_` string at any level.
- **Tokens of someone else** stay administrator-only: issuing, listing and revoking a personal
  access token for another principal needs `MANAGE_TOKEN` and the `ADMIN` role. One's own tokens
  follow "Settings and Access: tokens, configuration, own grants (M7 parts 7 and 8)".
- **Call sites.** `test_admin_only_call_sites.py` enumerates the fifteen call sites (five in
  `grants/service.py`, six in `identity/groups.py`, four in `identity/pats.py`) and fails on
  any other module that names one of the three actions. A new call site must go through the
  helper and into that test's `_GUARDED`.
- **Changes that need `ADMIN` because of what they concern (M12).** `require_admin_role`
  (`grants/admin.py`) refuses with a code of its own and audits it as the `reason`; a task or CI token
  is never an administrator there. Its callers: `policy/own.py` (revoking a policy that applies to the
  caller, dropping or rebuilding its table, deleting its environment, setting or shortening a retention
  that lets its table go, ending a protection that holds such a retention back, and creating a policy for
  oneself that reads a column masked for oneself), `PrincipalService.deactivate_principal` (an
  administrator), `DeployService.set_run_as` (an administrator's service account) and
  `RepositoryService.update` (`CODE_FIELDS`, while such an account is bound to a deployment). A new way to
  take a policy away must call `policy/own.py` first, and again with what it revoked before it
  commits. The other order of the masked-column rule is `refuse_masking_a_read_column`: a `409` for
  everyone, naming the policy, which whoever creates a mask may list. "Applies to the caller" is
  `PolicyResolver.any_applies`, which shares its condition with every read. Call the helper before
  anything is changed: a recorded denial commits. Pins: `test_policy_own.py`,
  `test_only_an_administrator_deactivates_an_administrator`,
  `test_only_an_administrator_binds_an_administrators_service_account`,
  `test_only_an_administrator_changes_what_runs_as_an_administrators_account`.
- **Not covered by the rule** (accepted, see "What is explicitly not defended"): a holder of
  `MANAGE_PRINCIPAL` can deactivate everyone who is not an administrator, and nothing
  reactivates a principal; `MANAGE_ENVIRONMENT` with `DEPLOY` and `RUN` can bind any active
  service account that is not an administrator as an environment's run principal. The run's
  token is a bound task token, confined to one environment, and never reaches the three; what
  it gains is data access as that service account in that environment. `DEPLOY` and `RUN` on an
  environment with a bound run principal, and `MANAGE_REPOSITORY` with both, reach the same
  data access. `MANAGE_PACKAGE_INDEX` can be granted as a single action; its holder cannot
  redirect a secret to a host of their choice, because a secret is bound to one use and only
  `MANAGE_SECRET` binds it (see "Package index credentials (M5c2c)"). Under `LocalProcessRunner` a
  holder who also has `DEPLOY` and `RUN` still reads what the worker reads (one trust domain):
  binding stops an index manager from redirecting a secret, not code that runs in the worker. Under
  `DockerRunner` a task container holds no credential, so there it holds against task code too
  (build-time code of an sdist still sees what its build holds). The rule is not retroactive:
  what a
  holder of one of the three created earlier (grants, memberships, tokens) stays.

**Mint hygiene and TTL cap.** `TaskTokenService.mint` rejects a malformed asset-scope
pattern before it can be minted: an empty or whitespace-only pattern, one with an empty
dot-separated component (`.*` splits to `["", "*"]`, `"bronze."` to `["bronze", ""]`,
`".a"` to `["", "a"]`), or one whose first component is a bare `*` (`*`, `*.x`, `*.*`) —
every shape that is malformed or fails to name one specific namespace, so it could never
usefully scope a token in the first place. None of these actually behave as a wildcard
that would match every namespace under the coverage matchers above — a pattern like `.*`
matches nothing, not everything, since no real namespace's dotted form starts with a
leading `.` — so they are rejected for being useless/confusing to declare, not because
leaving them minted would silently widen access. It also caps `ttl_seconds` at
`TaskTokenService`'s `max_ttl_seconds` (constructor parameter, default 86 400 seconds/one
day), so an unattended task's credential cannot outlive human review indefinitely just by
requesting a very long lifetime. In `lakana-server`, that cap is operator-configurable via
`Settings.task_tokens.max_ttl_seconds` (`lakana_core.config.TaskTokensConfig`, itself
`Field(gt=0)` so a non-positive configured cap fails at settings load, not by silently
rejecting every mint), read from `LAKANA_TASK_TOKENS__MAX_TTL_SECONDS` and threaded into
`TaskTokenService` by `deps.get_task_token_service`. The worker builds its own
`TaskTokenService` from the same setting to mint the bound tokens of Python tasks, so the value
must be identical on the server and the worker; a cap lowered on the server alone does not
apply to the worker's tokens. Both rejections raise
`ValidationError`, mapped to `422` over the REST API. `TaskTokenMintIn.ttl_seconds` (the
request schema) enforces only `gt=0` — `TaskTokenService.mint` is the single source of the
upper bound; do not reintroduce a static `le=` on the schema, which would silently
override an operator's configured cap above it.

**Bounding failed-authentication audit writes.** `get_principal`
(`lakana_server.deps`) does not record an `AUTHENTICATION_FAILED` `AuditEvent` for every
failed attempt unconditionally — that would let an attacker retrying a bad credential
flood the audit log one row per request. `lakana_server.auth_rate_limit.AuthAuditLimiter` is
a per-client (`request.client.host`) token bucket, refilling and capped at
`Settings.auth_audit.per_ip_per_minute` (`lakana_server.settings.AuthAuditConfig`,
`Field(gt=0)`, default 10) tokens per 60 seconds, read from
`LAKANA_AUDIT__SIGN_IN_FAILURES_PER_IP_PER_MINUTE` and constructed once on
`app.state.auth_audit_limiter` by the lifespan. `get_principal` consults it only on the
failure path: a client past its rate still gets `401`, but no row is written for that
attempt; the number of attempts suppressed since that client's last recorded failure is
attached to the next row that *is* recorded, as `detail.suppressed` (present only when
nonzero), so the flood stays visible in aggregate rather than one row per attempt. The
recorded `key_id` is truncated to 64 characters, regardless of how long the caller's
presented `key_id` was. The limiter's client dictionary is bounded at 10 000 entries
(oldest evicted first) and guarded by a lock, since FastAPI runs `get_principal` in a
threadpool. `X-Forwarded-For` is trusted only from the proxies in `LAKANA_TRUSTED_PROXIES`
(uvicorn's `proxy_headers`, `lakana_server.__main__`); unset, the client key is the TCP peer —
uvicorn's own default of trusting 127.0.0.1 is turned off. See the threat model's "Explicitly
not defended" for what an unlisted proxy means.

**Bounding successful-authentication audit writes (#217).** `get_principal` records
`AUTHENTICATION_SUCCEEDED` only when `lakana_server.sign_in_audit.SignInAuditLimiter`
(`app.state.sign_in_audit_limiter`, built by the lifespan from
`LAKANA_AUDIT__SIGN_IN_WINDOW_MINUTES`, `lakana_server.settings.ServerAuditConfig`, default 15,
0 to 1,440; server only) admits it: once per credential per window, the window running from the
last *recorded* row, so a poller writes one row per window, not none. The next recorded row carries
`detail.suppressed` (only when nonzero). A suppressed success writes nothing and commits nothing in
`get_principal` (`PatService.verify` writes `last_used_at` itself, at most once a minute). **Mechanism: in
process, not a database lookup** — a lookup would add a query to every authenticated request (and
an index on `detail->>'key_id'`), exactly the per-request database cost this exists to remove; the
price is that each server process records a credential once per window, and a restart records
again. **Key:** `(kind, key_id)` with `kind` `"pat"`, `"task"` or `"ci"` (a PAT, a task token and a CI token cannot share
a window), and the principal kept beside it: the same key id authenticating another principal is
recorded. Key ids are random and unique per table and a revoked token keeps its own
(`credential.py`, `unique=True`), so a revoked-and-recreated token is a new credential. **Every rule
can only add rows:** a failed attempt that parsed a key id (`forget`) makes that credential's next
success recorded (a token that works again after a refusal, e.g. after its principal was
reactivated, leaves a row; an attacker who knows a key id can at most cause one extra success row
per attempt, never hide one); a row whose write raised (`not_recorded`) makes the next success
recorded and counts this one; the dict is bounded at 10 000 credentials, least recently used
evicted, and an evicted credential is recorded at its next success (its pending count is lost);
only verified credentials are inserted, so an unauthenticated caller cannot grow it. Counts pending
when the process stops are not written (unlike `DenialAuditLimiter.drain`). Failures are
unchanged (`AuthAuditLimiter` above). `authenticate_before_body` already makes a request one
`get_principal` call, so a body route is not counted twice.

## Access as code: managed scopes and the override (#46)

An applied access file makes its scopes *managed* (`access_managed_scopes`). From then on the file
is the only way to change access there, so that what was reviewed in git is what holds.

- **Deactivation takes the lock.** `PrincipalService.deactivate_principal` takes the shared access
  lock for every principal type (skipped inside an apply, which holds the exclusive one), so it
  cannot race an apply into zero admins.
- **Guard placement.** `lakana_core.access.managed.guard_change` is called by each mutating
  service method, right after the method's own authorization and once the row it changes is
  loaded (so the environment of a revoke comes from the row, never from the request): `GrantService.grant`/`revoke`,
  the four `GroupService` mutators, `PrincipalService.create_principal`/`deactivate_principal`
  (service accounts only), `RowFilterService` and `ColumnMaskService` `create`/`revoke`, and
  `CiTrustRuleService` `create`/`update`/`enable`/`disable`/`delete`. A call that changes nothing
  (a revoked grant revoked again, an existing member added again, a disabled rule disabled) returns
  before the guard. An environment-scoped change is guarded when that environment or `instance`
  is managed; an instance-wide object only when `instance` is. The guard lives in the service,
  not the route, so every caller — REST, SDK, CLI, an apply's own services — meets it (rule 2).
- **Locks.** On Postgres the guard takes `pg_advisory_xact_lock_shared(ACCESS_LOCK_KEY)` and an
  apply takes the exclusive one, both until the transaction ends. A single-route change therefore
  waits for a running apply and cannot slip between its plan and its commit; guarded changes do
  not wait for one another. Inside an apply (`ACCESS_APPLY_KEY` in `session.info`) the guard
  returns at once: the apply already holds the exclusive lock and is the file.
- **The administrator count has a lock of its own (#724).** Guarded changes share the access lock,
  so it does not serialise two of them. Every change that can lower the number of active
  administrators therefore takes `lock_admin_count` (`lakana_core.grants.admin_lock`,
  `pg_advisory_xact_lock(ADMIN_COUNT_LOCK_KEY)`, exclusive, until the transaction ends) before it
  counts, and before any read of something another change may alter that decides whether to count (a
  grant's role and kind never change, and an early return lowers nothing). That covers revoking an
  instance ADMIN grant, held directly or through a group; deactivating a principal (both through
  `assert_admin_headroom`, also inside an apply); removing any member from any group, which takes
  the lock before it asks whether the group holds ADMIN (a grant to the group may commit right after
  that question, and a count that relies on the member must then wait for the removal); and an
  apply's own last check (`AccessService._recheck_lockout`). Under READ COMMITTED the second change
  waits for the first's commit, counts what it left and is refused with `LAST_ADMIN_MESSAGE`.
  For this count alone, changes that raise it (a grant, a new member, a reactivation) need no lock:
  a count never sees them before they commit, so on an instance with an administrator they can only
  make a check refuse, never let one through. (On an instance with no administrator at all,
  `assert_admin_headroom` lets every change through anyway.) The break-glass rule can be broken by
  raising, though, so a grant of instance ADMIN and a new member of a group that holds it take the
  lock as well (#32, below); `test_a_member_removal_decides_under_the_lock_while_its_group_gains_admin`
  now sees the removal wait for the grant. Deleting a group needs no lock, since
  it is refused while the group holds any active grant. The order is the access lock first, then
  this one: an apply holds the access lock alone and takes this one inside it. The break-glass count
  of OIDC sign-in (the unlinked administrators, #32 PR 2) counts under this lock too: linking a
  person, removing a passkey (`PasskeyService.remove` takes the lock before it counts) and every
  change `assert_admin_headroom` guards; see "OIDC sign-in (#32, PR 2)". On SQLite nothing is
  taken, as with the access lock. `packages/lakana-core/tests/test_admin_count_postgres_integration.py` races two
  removals per pair on a real Postgres, and a grant to a group against the removal of its member and
  the revoke of the other administrator; each test commits the first change only once
  `pg_stat_activity` shows the second waiting on the lock, or finished.
- **The override needs ADMIN.** `?override_managed=true&override_reason=...` (the server's
  `get_managed_write_principal`; one without the other is 422) sets
  `PrincipalRef.managed_override_reason`. The guard then asks `holds_instance_admin` itself, even
  on routes whose own action is `MANAGE_POLICY` or `MANAGE_PRINCIPAL`: holding those must not let
  a caller step around a reviewed file. A refusal is recorded as `AUTHORIZATION_DENIED` (reason
  `managed_override_not_admin`) through the service's own `AuditingAuthorization` limiter. The
  reason is checked like a break-glass reason (10–500 characters, one line, no control or
  invisible characters). The override records `MANAGED_SCOPE_OVERRIDDEN` (`scope`, `change`,
  `reason`) and an open `access_overrides` row in the change's own transaction, so a failed change
  leaves neither. Every plan lists open overrides as drift; the next apply resolves them and
  reverts each change the file does not list. An override in a scope no file manages is refused
  (422), so a stale flag in a script never hides a change.
- **The one exemption: lockout recovery.** `bootstrap_if_needed` grants the bootstrap principal
  ADMIN when no active administrator exists. That grant runs inside `lockout_recovery(session)`,
  which lets it pass the guard: recovering from a lockout must never depend on the file (a file
  that removed the last admin path, or an admin deactivated by hand, would otherwise leave the
  instance with no way in). It is still recorded as an override with a fixed reason, so the next
  plan shows it as drift and an apply that does not list it reverts it. Nothing else sets the flag.
- **Not guarded, by design.** PAT issue and revoke (tokens are never in a file), user principals
  (people are not in a file; an override on their routes is refused with 422), the cascades of
  dropping a table or an environment (`revoke_attached` removes what can no longer apply), their
  restore (`undrop_table`, `restore_environment`), and deploy run-as. The drop cascades only take
  access away. A restore is the exception: it re-adds the grants and policies the object had, so
  that an operational recovery never depends on the file. In a managed scope the next plan lists
  those as removals (`-`), and the next apply removes them unless the file lists them.

## Query isolation: credential scoping, not blacklisting (M2/M3)

**This is running code, not a plan.** The query executor
(`lakana_worker.executor`, whose connection lives in the query child `lakana_worker.query_child`
since M5c3a), the rewriter (`lakana_core.query_rewrite`), and the DuckDB
integration shipped in M2; M3c extended the rewriter with row filters and column masks.

Policy enforcement works by rewriting SQL — but a rewriter can be bypassed by a query
that reads bytes directly, e.g.
`SELECT * FROM read_parquet('s3://…/managed/gold/customers/…')`. Blacklisting function names
(`read_parquet`, `ATTACH`, `INSTALL`, `COPY … TO`) is a losing game: DuckDB ships new
file-reading functions regularly, and the list is always one release behind.

**Known gap, narrowed by allow-list mode.** In local `file://` mode there is no cloud
credential to scope. The query process runs in the same allow-list mode as everywhere else
(see "Allow-list mode" under "The query child"): it opens the directories of the tables the
query reads, its private temp directory and the CA bundle, and DuckDB refuses anything else
at planning, a `..` path, a symlink out of a table directory (DuckDB compares real paths) and
a glob above a table directory included. What remains, reachable only if the guard is
passed: reading inside the allowed table directories, which includes the files of a table
nested in another's location and a raw claim whose listing a later external read would pick
up; the temp directory; reading the CA bundle. DuckDB would also let a statement write where it
may read; the child runs no statement that writes (`COPY … TO`, `INSERT`, `UPDATE`, `DELETE`,
`MERGE`), at the top level or nested inside a `SELECT`, nor a function that runs SQL given as a
value (see "The child runs one SELECT" and "And that SELECT writes nothing" under "The query
child").

**An `EXTERNAL` table's `location_pattern` claims an exclusive `raw/<dir>` directory,
never an arbitrary glob.** `lakana_core.catalog.external_location.parse_external_location`
confines every `location_pattern` to `raw/<dir…>/<basename-glob>`: the directory (the
table's **claim**) is exclusive to one table per environment, and the glob matches only
direct children of the claim, never a subdirectory, whatever `Storage.list` itself
returns — reading a raw file by any other means (a direct `fnmatch` against a stored
pattern, for instance) reopens the bypass this confinement exists to close.

Exclusivity is enforced at three points, not just one, because a row created before this
scheme existed — where `tables.external_claim` is `NULL` — must not go unchecked:
- **Create time:** `check_claim_free` runs under an environment row lock (taken only around
  the check and the insert, after the pattern has already been listed and read, so a slow
  storage listing never serialises unrelated creates behind it), and treats a `NULL`-claim
  row as claiming nothing only if its own stored pattern *also* fails to parse — a `NULL`
  claim whose pattern *would* parse is still compared for overlap, fail closed.
- **The migration backfill:** revision `0011` sets `external_claim` on every pre-existing
  `EXTERNAL` row whose stored `location_pattern` already happens to parse under the new rule
  (a self-contained, duplicated parser, since a migration must not import application code);
  a row whose pattern doesn't parse is left `NULL` and stays fail-closed until re-created.
- **Query time:** the worker re-parses the stored pattern, refuses to read unless
  `external_claim` is set and equals the freshly parsed claim, and re-runs `check_claim_free`
  itself (`exclude_table_id` set to the row's own id) as defence in depth against a claim that
  reached the row by some path other than `create_external_table` — a direct mutation, or a
  future bug. Any of these failing fails the query outright; no result is written.

`claims_overlap`'s component comparison uses Unicode canonical caseless matching
(NFD, casefold, NFD again — not a single NFC-then-casefold pass, which disagrees with the
canonical algorithm on some characters), so `raw/Customers`
and `raw/customers` — or an NFD- and an NFC-encoded `raw/café` — are still caught as the
same directory on a case- or normalization-insensitive local filesystem. **Known gap, closed
for Lakana's own reads (#70):** on local (`file://`) storage, a symlink placed under a table's
`raw/` claim is skipped by the listings, and `Storage.read` and `Storage.read_end` refuse a link at the object's
name or on the way, so the schema inference at creation and the worker's listing of the claim
no longer follow it (a check by path: a link swapped in between the listing and the open is
refused by the open's `O_NOFOLLOW` only at the last component). Files of the local backend, streamed objects included, are created
`0666` less the process umask (#70, by decision: the operator sets `umask 027` so that a worker in
the server's group can read them and nobody else can; `deploy-with-compose.md`, "A storage root on
a local directory"). Never hard-code a narrower mode in one writer: a worker of another user then
fails to read the object. The query process does not
follow one either: allow-list mode refuses a symlink whose target lies outside the
directories the query may open (unless it points into another table the same query reads).
Placing one needs write access to the *host* filesystem underneath the storage root.

**What a worker remembers between queries is which files a manifest names, and nothing else.**
Iceberg never changes a manifest, so the worker keeps the paths of its live data files
(`lakana_core.catalog.datafiles.ManifestCache`, in memory, at most 32 MiB by the size Python gives
for every string and tuple it keeps). That saves reading and
decides nothing:
- Every query is authorized, resolves its policies, and reads the table's metadata file and manifest
  list with its environment's credentials, as before. A right that was taken away, a revoked secret
  or a dropped table is seen by the next query.
- The path of every manifest is checked against the table's location before the cache is asked, and
  every data file against the most specific owner after it, known or not.
- The key is the manifest's full path, its length and its snapshot, and a digest of the environment,
  the storage root and every storage option, credentials included
  (`ResolvedStorage.access_digest`). Another environment on the same bucket, or the same one with a
  changed secret, reads for itself.
- A manifest whose length differs from the one its manifest list states is refused, before anything
  of it is parsed or kept (`_read_whole`, the one place that reads a manifest). A query
  fails with a sentence that names the table and no path, and once the file is repaired the next
  query on any worker reads every row. Only the length is compared: noticing bytes that changed in
  place is the storage's part, with its own checksums. The true length is what Lakana and pyiceberg
  state, pyiceberg through the Iceberg REST catalog as well; other engines were not tried (`test_every_manifest_lakana_writes_has_the_length_its_list_states`
  and, on an object store, `test_every_manifest_states_its_true_length_whoever_wrote_it`).
- The same check stands before every decision taken from a manifest: which files a write takes over,
  replaces or merges, which open versions a history write closes, the watermark of an incremental
  append, and which files maintenance keeps (`manifest_entries`, and `CheckedManifests` where pyiceberg
  does the reading). Nothing is committed and no file deleted then: maintenance reads what the
  remaining snapshots refer to before it commits the expiry. The answer is the sentence a query gets
  (`MANIFEST_LENGTH`, code `unsupported_table`), given after the caller was authorized. A commit through the Iceberg REST
  catalog whose own new manifest has another length than stated is refused with the text for a manifest
  that cannot be read. Lakana also refuses a commit whose manifest list states no live files for a manifest
  that has some (`added_data_files`, `check_counts`), with no request more; counts left out are allowed. A new reader of manifests goes through one of the two
  (`test_nothing_is_committed_or_deleted_by_a_manifest_of_another_length`).
- At most one byte more than the stated length is read. The manifests fetched ahead therefore take at
  most 16 MiB, whatever lengths the writer of a table states.
- A manifest list, a metadata file, a refusal (a live delete file, a wrong length) and a failure are
  never kept.
A manifest that is deleted or damaged after a worker has read it whole is therefore noticed only by a
worker that does not know it, and the one that does still has the right answer; Lakana deletes one
only when no kept snapshot names it. The tests are in `packages/lakana-core/tests/test_datafiles.py`
and at the end of `packages/lakana-worker/tests/test_pipeline.py`.

### The query child (M5c3a)

**A second try resolves nothing anew.** `execute_query` and `execute_query_parts` run a read that ran out of memory or
temporary disk once more with two threads (`executor._with_a_second_try`), in a new child, after the first and its
directory are gone. Both use the same rewritten SQL, values, policies, snapshot and read prefixes, decided before the
first; both together stay inside the time limit. So a right revoked in between takes effect as during any running
query: at the next one. Never for a write (`stream_query`), after the memory watchdog's stop (`MemoryStopQuery`), with a
broken disk (`DiskErrorQuery`), or once a part was handed over. Under a row filter or mask the message stays the fixed
text; `SECOND_TRY_FAILED`, a constant, is added after it. `second_try_threads` tells the submitter of a query that
succeeded that its first try ran out of memory, beside `peak_memory_bytes`, which it could read before.

**A signed address lasts as long as its query may run.** Each presigned URL opens one file, for reading, until it
expires; whoever holds it needs nothing else, and a right revoked meanwhile does not end it. It is valid for the
query's time limit, which counts both tries, plus the kill grace and 60 seconds for the time between signing and the
child's start (`executor.signed_address_seconds`, the one formula for `pipeline.py` and `drift_phase.py`): 970 s with the
defaults, at least 300 s and at most seven days, Lakana's own limit (a version 4 signature of S3 allows no more
either). An address signed with temporary credentials ends
with them, if that is sooner. DuckDB opens a file when it gets to it, so a shorter validity fails a long query with a
403. What keeps an address from a user is unchanged: it is in the child's request but not in the statement's text, and
is redacted from a stored error message.

Every query (a read, a write stream, a describe, and the start-up check) runs in a child process,
`python -I -B -m lakana_worker.query_child`, started by `lakana_worker.query_process`. The worker's
own process opens no DuckDB connection and imports no `duckdb`.

- **What it is given** is its request, written to its standard input: `mode`, `sql`,
  `parameters`, `read_prefixes`, `ca_bundle`, `spill`, `low_disk`, `memory_limit`, `threads`,
  `temp_directory`, `max_temp_directory_size`, `batch_rows`, `extension_directory` and
  `parent_pid`: the rewritten SQL and the values it reads as variables (the presigned URLs among
  them), the locations it may open, the path of its CA bundle, whether it may spill and whether the disk was short, the limits
  DuckDB applies, and two process facts. No
  database URL, no storage credential, no token, no secret.
  `test_the_document_has_exactly_the_fields_the_child_is_given` pins the list.
  The request is at most 64 MiB (`MAX_REQUEST_BYTES`; one presigned URL per data file, about
  0.5 kB each). The executor measures it before it starts a process and refuses a larger one with
  a message that names the number of files; the child keeps its own check.
- **It may have been started before its query** (`lakana_worker.ready_process`,
  `LAKANA_WORKER__READY_QUERY_PROCESS`, on by default). The worker keeps one process that has imported
  its modules and waits in the read of its request. Until then it knows no query, person, table,
  address or limit, has no DuckDB connection, and its private directory is empty. A process still
  serves **one** query: it reads its input to the end before anything runs, has no loop and ends with
  `os._exit`; a second request to it makes the first one unreadable
  (`test_a_second_request_to_the_same_process_is_never_run`). The next one starts at the hand-over, so
  it exists while another person's statement runs, under the same user. That statement cannot reach
  it: DuckDB opens only the allowed locations and has no function that signals or opens a process, and code
  that got out of DuckDB could already reach the worker itself. The holder has no field for anything
  of a query, only a process and its directory. All of them are started by one thread that lives until they are
  reaped, because Linux ends a child with the thread that started it. **Residual:** how soon a
  query starts tells whether another one ran just before, less than the waiting line shows.
- **Its environment** is built from scratch: `PATH`, a private `HOME` and `TMPDIR` inside its
  private `lakana-spill-*` directory, a fixed `OPENBLAS_NUM_THREADS=1` (numpy would start idle
  threads), and the worker's `TZ` when it has one (DuckDB takes the session zone from it). Nothing else of the worker's environment reaches it
  (`test_the_child_sees_nothing_of_the_workers_environment` reads a running child's
  `/proc/<pid>/environ`). `-B` keeps it from writing bytecode.
- **No descriptor** but the three pipes (standard input, output, error) is inherited, and
  descriptor 1 is pointed at standard error before anything runs, so DuckDB's progress bar or an
  extension's print cannot get into the result stream.
- **The connection is opened with `threads` and `async_threads`** (`connection_config`):
  DuckDB 2.0 starts a pool of I/O threads per connection, one per core by default (80 on a
  20-core machine, 84 OS threads per query process against 23 on 1.5.5); the child asks for
  `ASYNC_THREADS_PER_THREAD` (4) per processor thread. `async_threads` exists only as a
  connection option: `SET async_threads` is refused once external access is off.
- **`SET extension_directories`** (DuckDB 2.0's list-valued name; a string fails the cast) is
  the first statement. A child with an empty `HOME` would look for `$HOME/.duckdb/extensions`,
  find nothing and try to download `httpfs`; it is told the worker's `~/.duckdb/extensions`
  instead (the image fills it at build time, a worker without it on the first query of remote
  files), so it loads the extension without network access. Then `allow_community_extensions = false` and
  `allow_extension_repositories = 'forbidden'`: the default (`undecided` on 2.0.0, which may
  still change to `allowed` at run time; `hosts` on 2.0.1, under which `CREATE EXTENSION
  REPOSITORY <host>`, new syntax in 2.0.1, adds a repository by its host name) can be loosened
  or used, `forbidden` cannot change and refuses `CREATE EXTENSION REPOSITORY` in every form
  (2.0.1: "allow_extension_repositories is 'forbidden', which does not allow adding any
  repository"). On the configured connection that check is the third layer, and DuckDB 2.0.1
  never reaches it: external access is off, so it first fails to open the repository file under
  `HOME` (`Permission Error: Cannot access file ".../extension_repositories/<host>.duckdb_extension.repo.json"`),
  and behind that the lock refuses adding or dropping a repository.
  `test_no_setting_can_be_changed_once_configured` pins that the configured connection refuses
  the host form and the move back to `hosts` or `allowed` (whichever layer answers);
  `test_forbidden_alone_refuses_an_extension_repository` pins `forbidden` by itself, on a
  connection with external access on and no lock, by its message, with nothing written under
  `HOME` (under the default `hosts` the statement installs `httpfs` and fetches
  `https://<host>/.well-known/duckdb-extension-repo.json`). All
  three read back in `test_the_connection_holds_no_credential_and_loads_nothing_by_itself`, and
  in a real child in `test_a_child_reads_back_the_settings_duckdb_2_names_differently`.
  `LAKANA_WORKER__EXTENSION_SOURCE` (request field `extension_source`, `duckdb` or `none`) changes
  only the install: `duckdb` is `INSTALL httpfs`; `none` sets `autoinstall_known_extensions =
  false` and runs `LOAD httpfs` only, so nothing is downloaded, and a missing file is an
  `ExtensionUnavailable` naming the path DuckDB looked for (also run by the start-up check, which
  stops the worker). A mirror form was dropped: DuckDB 2.0 has no https client in core, and
  `INSTALL ... FROM 'https://...'` fetched from DuckDB's own server.
- **`httpfs` only for remote files** (`reads_remote_files`): the child loads the extension when one
  of the request's prefixes is a URL. A query whose prefixes are all local, or that reads no table,
  runs without it: such a child has no HTTP client, and `autoload_known_extensions = false` and the
  one-`SELECT` rule keep the statement from loading one. The settings that belong to the extension
  (`s3_*`, `ca_cert_file`, `enable_server_cert_verification`) do not exist there and are set only
  with it. DuckDB checks the allow-list before it looks for the extension that reads an address, so
  a remote address in a local query is refused with the same words
  (`test_a_remote_address_is_refused_in_the_same_words_with_and_without_httpfs`; an `ATTACH` would
  differ, and is refused before as no `SELECT`). The check of the extension's signature is never
  changed, and the start-up check of `none` still loads the extension whatever the storage.
- **The child dies with the worker:** `PR_SET_PDEATHSIG` (Linux), and a `parent_pid` check at
  start that refuses to run for another parent.
- **Allow-list mode.** The connection runs with `enable_external_access = false`,
  `allowed_paths = [the CA bundle]` and `allowed_directories = [read_prefixes]`, replacing
  `disabled_filesystems = 'LocalFileSystem'` (under which DuckDB 2.0 cannot load its CA bundle,
  so every HTTPS read failed). The prefixes are **per query and per table**: the location of
  each table the query reads (an Iceberg table's id-suffixed location, an external table's
  `raw/<dir>` claim) in the form its files' URLs take, made by
  `Storage.read_url_prefix` (local: the absolute directory plus `/`; remote: the signer's URL
  of `<location>/<sentinel>` without query, fragment and sentinel, so path-style, virtual-host
  and SAS URLs come out right without parsing endpoints; any other shape raises). An Iceberg
  location that does not start with the environment's root is refused, so a foreign commit
  through the REST catalog cannot widen the list to another host. A direct `execute_query`
  call without prefixes can open nothing. `query_child.configure`'s order is load-bearing and
  documented in the module docstring: `ca_cert_file`, `temp_directory`, `allowed_paths` and
  `allowed_directories` must be set before `enable_external_access = false` (DuckDB refuses to
  change them afterwards); the limits after it; **`lock_configuration = true` last**, after
  which no `SET`, `RESET` or `PRAGMA` of any setting succeeds while `SET VARIABLE` still does
  (probed on 1.5.5 and 2.0.0). The lock holds **settings only**: behind the guard (which
  refuses `SET` itself) it stops `SET`/`RESET`/`PRAGMA`/`SET GLOBAL` of `http_proxy` (a proxy
  would receive the query's presigned URLs; it defaults from `HTTP_PROXY`, which the child's
  environment does not have), `extra_http_headers`, `ca_cert_file`, `lambda_syntax`,
  `error_on_division_by_zero` and `allow_extension_repositories`. It does **not** stop a secret: after the lock
  `CREATE SECRET (TYPE http, HTTP_PROXY …)` and `CREATE SECRET (TYPE http, EXTRA_HTTP_HEADERS …)`
  still succeed, and a proxy secret then received `HEAD http://<store>/…?X-Amz-Signature=…`
  over plain HTTP (the Compose default) or a `CONNECT` over HTTPS, on 1.5.5 and 2.0.0 (review
  of #279).
- **The child runs one SELECT, checked by DuckDB's own parser.** Before anything is
  configured, `serve` splits the request's SQL with `connection.extract_statements` and runs it
  only if that is exactly one statement of type `SELECT` (every mode sends one: a read, a write
  stream, and a describe, which wraps it in `SELECT * FROM (…) LIMIT 0`; the start-up check runs
  no SQL). Anything else is an `internal` failure ("the query process was given something other
  than one SELECT statement. This is a defect of Lakana"), nothing run: a second statement,
  `CREATE SECRET`, `SET`, `SET VARIABLE`, `PRAGMA` that sets something, `ATTACH`, `INSTALL`,
  `LOAD`, `COPY`, `CALL`, `EXPLAIN`, a `CREATE`. Pinned by
  `test_a_proxy_secret_in_the_statement_is_refused_before_anything_runs` (red before the check:
  the stand-in proxy received the presigned URL) and
  `test_anything_but_one_select_is_refused_by_the_child`. Together with the lock this closes the
  proxy and header routes for SQL past the guard.
- **And that SELECT writes nothing, checked by DuckDB's parse tree.** On DuckDB 2,
  `extract_statements` reports a write inside a CTE as one `SELECT`, at any depth (a subquery, a
  `UNION` branch, `EXISTS`, a lambda): `WITH x AS (COPY … TO …) SELECT 1`, and `INSERT`, `UPDATE`
  and `DELETE … RETURNING` in a CTE (`MERGE` and `COPY … FROM` in a CTE are parser errors). Without
  this check it ran on 2.0.0: in remote mode a nested `COPY` wrote into the query's private temp directory,
  which `max_temp_directory_size` does not bound (it limits spilling only), so a query could fill
  the worker's temp file system until its time limit; in local mode it wrote into a table
  directory. So after the statement check, still before anything is configured, `serve` asks
  DuckDB for the tree (`SELECT json_serialize_sql(?)`, the SQL bound as a value) and runs the
  statement only if `query_child.reads_only` accepts it: one statement, no `"error"`, and every
  query node anywhere in the tree of a type in `READING_QUERY_NODES` (`SELECT_NODE`,
  `SET_OPERATION_NODE`, `RECURSIVE_CTE_NODE`, `CTE_NODE`). An allow-list, so `COPY_QUERY_NODE`,
  `INSERT_QUERY_NODE`, `UPDATE_QUERY_NODE`, `DELETE_QUERY_NODE` and any node type a later DuckDB
  adds are refused; an object with the fields of a query node (`modifiers`, `cte_map`) counts as
  one whatever its type is called. The tree shows SQL given as a value only as text, so the same
  walk refuses any call (in `FROM` or as an expression, any schema or catalog, quoted, upper-case
  or as a method) of a function in `SQL_RUNNING_FUNCTIONS`: `json_execute_serialized_sql`,
  `query`, `query_table`, `json_serialize_plan`, and `postgres_*`/`mysql_*` query functions of
  extensions the child never loads. Without it, `SELECT * FROM
  json_execute_serialized_sql(json_serialize_sql('WITH x AS (COPY … TO …) SELECT 1'))` passed the
  node check and wrote the file in both modes on 2.0.0 (review of #286). The list was derived
  from 2.0.0's `duckdb_functions()` like the guard's blacklist; its docstring records how and why
  `json_serialize_sql`, `json_deserialize_sql`, `aggregate` and the `pragma_*` functions are left
  out. Anything else, and a serialisation that raises or reports an
  error, is an `internal` failure (`WRITES_IN_SELECT`: "the query process was given a SELECT that
  may write … This is a defect of Lakana"), nothing run. The guard refuses all of these first
  (sqlglot cannot parse `COPY` in a CTE; `_reject_statements_inside` refuses the other writes;
  the table-function allow-list and the blacklist refuse the SQL-running functions). Pinned by
  `test_a_write_nested_in_a_select_is_refused_before_the_connection_is_configured`,
  `test_a_copy_nested_in_a_select_writes_nothing_into_the_temp_directory` and
  `test_a_copy_nested_in_a_select_writes_nothing_into_a_table_directory` (red on 2.0.0 before the
  check, and the serialised form before the function check: the file was written), and the
  guard-accepted shapes in
  `test_one_select_in_any_spelling_still_runs` (`WITH`, `WITH RECURSIVE`, `MATERIALIZED`,
  FROM-first, `VALUES`, set operations, `PIVOT … IN`, `UNPIVOT`, lambdas, JSON arrows, window and
  `FILTER`, subqueries) still run. What still parses as one `SELECT`: on 1.5.5 a
  reading `PRAGMA` (`PRAGMA version`, `PRAGMA table_info`, read-only `pragma_*` calls, refused by
  the guard; on 2.0.0 its type is `PRAGMA` and the child refuses it), and every function a
  `SELECT` can call, which the guard and allow-list mode govern. A `PIVOT` without an `IN` list of its `ON`
  column (DuckDB then creates a type first: `[CREATE, SELECT]` on 1.5.5, `MULTI` on 2.0.0) is
  refused by the guard (`query_rewrite._reject_pivot_without_values`, both syntaxes, `UNPIVOT`
  unaffected) with `PIVOT_VALUES_MESSAGE`, so the user gets the next step rather than the child's
  defect message (review round 2 of #279).
- **What DuckDB enforces** (probed on 1.5.5 and 2.0.0, and pinned by
  `test_query_allow_list.py` against TLS servers in the test process): another host, scheme
  or port, `169.254.169.254`, user-information tricks and a sibling directory (`t10` against
  `t1/`) are refused at planning with a `Permission Error`, which the child reports as
  `invalid` with a fixed text that names no path ("the query tried to open a file or an
  address that is not one of the tables it reads"); locally also `..`, a symlink out of an
  allowed directory and a glob above one. `INSTALL` and `duckdb_extensions()` are refused (the
  extension directory is not allowed); `LOAD` of a built-in extension works. httpfs refuses
  writes to http(s).
- **The child checks the file lists itself, before anything runs.** DuckDB compares URL
  strings and lets a URL's `..` through to the server. So every string of every list-valued
  variable must start with one of the prefixes, and the rest (up to `?` for a URL) must hold no
  `.`/`..` segment, also once percent-decoded and split at `/` and `\`, and no `%2e`; each prefix
  must end in `/`, a remote one be `http(s)://host[:port]/` plus a non-empty path without user
  information, query or fragment, a local one be absolute, `normpath`-canonical and not `/`;
  the CA bundle must be absolute. A violation is an `internal` failure ("a file of the query
  lies outside the locations it was given. This is a defect of Lakana"), not retried, and
  nothing is configured or run (`file_outside_prefixes`, with a property test).
- **The CA bundle** (`lakana_worker.ca_bundle`) is one PEM file, resolved once at start-up and
  logged by path, never by content: `AWS_CA_BUNDLE`, then `SSL_CERT_FILE`, then the first
  readable file of DuckDB 2.0's own system list, then `certifi.where()`. A variable naming a
  missing, unreadable or non-PEM file stops the worker at start-up with a message that names
  it. The bundle is the connection's `ca_cert_file` and its only `allowed_paths` entry, so SQL
  past the guard could read it with `read_text`; that is public data, and the start-up check
  keeps it so: a bundle holding any PEM private key (a `BEGIN … PRIVATE KEY` header: PKCS#8,
  encrypted, RSA, EC, DSA, OpenSSH), from a variable or the system store, stops the worker with a
  message naming the file and the variable, never the key. DuckDB's refusal to read it
  (`Cannot read a CA certificate bundle`) is classified `internal` with a message naming the
  bundle, both variables and the network-settings page; it should not occur once configured.
  **Both 1.5.5 and 2.0.0 verify the store's certificate already** (probed with the fixture:
  `enable_server_cert_verification = false` notwithstanding, a certificate of another
  authority fails with `IO Error: SSL peer certificate or SSH remote key was not OK error for
  HTTP HEAD to '<presigned URL>'`, the same text on both); setting `ca_cert_file` changes which
  authorities are trusted, not whether. `configure` still sets
  `enable_server_cert_verification = true` (after `ca_cert_file`, before the lock), so the
  behaviour does not rest on a default that reads as off. A failed verification (#277) is
  `internal`, not `transient`: a retry meets the same certificate, so the task fails on its
  first attempt. The message (`STORE_CERTIFICATE_UNVERIFIED`) names the bundle, both variables
  and the network-settings section, and the store by `host:port` only: DuckDB's text quotes the
  presigned URL, so the child takes the netloc of the quoted URL and says it only when it is the
  netloc of one of the request's own prefixes (no user information), otherwise "the object
  store". Only an `IO Error` with that text counts (an error of another type quoting it, which
  SQL can produce, keeps its own class; and the class is checked beside the text, pinned by
`test_a_certificate_text_on_an_error_that_is_not_an_io_error_is_not_taken_for_one`). Lakana words the message itself, so the executor adds
  no "run it again" advice and `pipeline._without_the_value` keeps it under a policy. Pinned by
  `test_a_store_certificate_of_a_foreign_authority_fails_once_and_is_not_retried` (and its
  right-authority twin) and the `failure` unit tests. DuckDB's own HTTP retries
  (`http_retries`) still repeat the handshake inside the one attempt.
- **What allow-list mode still leaves open** (reachable only past the guard; the guard is the
  first layer, credential scoping the structural one):
  - **Closed by DuckDB 2.0.1: the whole store host:port, not just the prefix**, for SQL that
    spells a literal URL. On 2.0.0 a `..` or `%2e%2e` segment passed DuckDB's string check (the
    HTTP client normalised `..` and asked for the other path; without a signature the store
    answers 403, so the reach was what it serves without authentication on that port). 2.0.1
    refuses such a URL (`..`, `./..`, `%2e%2e`, `%2E%2E`) with a `Permission Error` before any
    request, reported as `invalid` with the fixed text, and the worker requires
    `duckdb>=2.0.1` for it. Pinned by `test_a_literal_dotdot_is_refused_and_reaches_no_server`
    (red on 2.0.0; it replaced `test_known_residual_a_literal_dotdot_reaches_the_same_server`).
    Not in DuckDB's release notes; found when the pinned residual failed on 2.0.1. "Dot
    segment" is meant as RFC 3986 says: `..;` (`t1/..;/t2/a.parquet`) is no dot segment, passes
    2.0.1, and reaches the store unchanged. S3 and SeaweedFS take the path literally, so it stays
    inside the prefix there; a front end that strips `;` path parameters before normalising (as
    Tomcat-style servers do) would resolve it to `t2`. Not a concern for the stores Lakana
    supports, but an operator who puts such a proxy in front of the store reopens the residual.
  - **Unsigned requests to the allowed prefixes**: objects of a table nested in another's
    location; the same 403 limit.
  - **Redirects are followed.** httpfs follows a 3xx from an allowed URL to another host
    without consulting the allow-list (1.5.5 and 2.0.0;
    `test_known_residual_a_redirect_from_the_store_is_followed_to_another_host`). The reach is
    what the store itself redirects to; a query cannot choose the target. When the host
    redirected to presents a certificate that fails, DuckDB quotes the original URL, so the
    certificate message names the trusted store's host:port, not the failing host: misleading
    for the operator, but nothing leaks.
  - **Method and payload:** GET and HEAD only; httpfs refuses writes to http(s). No credential
    is sent (none is held); `http_proxy`/`extra_http_headers` are locked as settings, and a
    secret that sets them cannot be created, because the child runs nothing but one `SELECT`.
  - **Local `file://` mode:** reading inside the allowed table directories, the temp
    directory, and reading the CA bundle (see "Known gap" above). A write (`COPY … TO`, also
    nested in a `SELECT` or run through a function that runs SQL given as a value) is refused by
    the child's statement checks before DuckDB is configured.
  - **DNS:** the store's name is resolved per request; the operator's DNS decides.
  - Unchanged: the SeaweedFS gateway's gRPC port 18333 (not HTTP), and Python tasks (trusted
    code, not the query process).
- **A result counts only with exit status 0, the pipe read to its real end and the Arrow
  end-of-stream marker as the last eight bytes.** pyarrow reads a stream cut at a message boundary,
  or after a `SIGKILL`, as a clean end with fewer rows, so the worker checks all three itself.
  A read stores its result, and a write commits its snapshot, only after the supervisor's batch
  iterator has ended normally: batches arrive before that proof, and a partial result is never
  stored or committed.
- **A signal the worker did not send** (the kernel's out-of-memory killer, an operator) is a
  retryable `internal` failure; any other incomplete result is a non-retryable `internal` one with
  a generic message.
- **A process boundary, not a sandbox.** The child runs as the worker's user and sees the worker's
  files and network. What keeps a query from a credential is that the child holds none, as above;
  what it adds is that the worker can stop it for good.

**The structural control is that DuckDB never receives a credential broader than the
query's authorized scope.** The executor resolves table references through the catalog
into the concrete file list a principal may read and hands DuckDB presigned URLs for
exactly those files, each address for one file and for reading only, on a connection, in a process of its own, that holds no object-store credential of its own —
the ambient `AWS_*` credentials DuckDB auto-populates are cleared, persistent secrets are
off, and the connection opens only the locations of the tables the query reads, in allow-list
mode (`lakana_worker.query_child`'s module docstring says why each of those is separately
load-bearing). A crafted query then has no
unauthorized bytes to reach — not because a check caught it, but because the process never
holds a credential that reaches them. AST blacklisting (`query_rewrite.check_blacklist`)
still runs as defence in depth; it is explicitly not meant to be the primary control —
**catalog resolution and credential scoping are what make an unauthorized read
structurally unreachable (cloud storage), regardless of which DuckDB function a query
calls; the blacklist only turns the common, obvious bypasses into a clear error instead
of a confusing one.** In local `file://` mode there is no cloud credential to scope, so
that structural guarantee does not hold — see "Known gap" above: catalog resolution,
allow-list mode (the directories of the query's own tables) and the AST blacklist are the
controls there, and the threat model's "Bypassing policy by reading files directly" row says
so too.

`_BLACKLISTED_FUNCTIONS` covers every file-reading, SQL-evaluating, or
secret-revealing DuckDB table function found by inspecting DuckDB 1.5.5's function list,
swept again on 2.0.0 (a diff of `duckdb_functions()`: 225 names new, the 18 new table
functions refused by the allow-list below, the scalars read one by one) and on 2.0.1 (see
"The 2.0.1 sweep" below)
— `query`/`query_table`/
`json_execute_serialized_sql` each evaluate a string argument as SQL/a table reference
(`json_execute_serialized_sql` takes `json_serialize_sql`'s own output, so a query naming
only that one function can still run arbitrary SQL from a string), the scalar
`json_serialize_plan` plans the SQL text it is given and DuckDB folds `getvariable(...)` into
the plan, so it would show the session variables that carry a table's file URLs, the `parquet_*_metadata`
family and `sniff_csv` read a named file's structure or contents directly, `read_duckdb`
opens another DuckDB database file, and `which_secret` discloses which configured
credential DuckDB would use for a path. **Introspection** is a fourth class:
`current_query()` returns the *rewritten* statement as result data — the row-filter and
column-mask text spliced into the CTEs and the bound-parameter names, which a write run
could persist into a table others read — so mask and filter text would no longer be
hidden from the caller. It is blocked together with `current_setting`, `duckdb_settings`,
`duckdb_secrets`, `duckdb_extensions`, `duckdb_databases`, `duckdb_memory`,
`duckdb_temporary_files`, `duckdb_external_file_cache`, `duckdb_logs`,
`duckdb_logs_parsed`, `duckdb_log_contexts`, `enable_logging`,
`duckdb_prepared_statements`, `duckdb_variables`, `getvariable`, `duckdb_views`, `duckdb_tables`,
`duckdb_columns`, `duckdb_constraints`, `duckdb_dependencies`, `duckdb_indexes`,
`duckdb_schemas`, `duckdb_sequences`, the `pragma_*` table functions (`pragma_version`,
`pragma_platform`, `pragma_user_agent`, `pragma_database_size`, `pragma_metadata_info`,
`pragma_storage_info`, `pragma_table_info`, `pragma_show`), `sql_auto_complete`,
`duckdb_profiling_settings` and the catalog macros `pg_get_viewdef`,
`pg_get_constraintdef`, `pg_get_expr`, `get_block_size`; the
error names only the function, never policy text or a path. A new introspection function
in a DuckDB upgrade needs adding here. **`stats()` is blocked too**: DuckDB reads Parquet
statistics at bind time, below the rewriter's CTE `WHERE`, so `stats(col)` returned the
min/max (and on strings a prefix, on 2.0.0 the whole value) of rows a row filter hides.
**State-changing and name-dispatching functions** came with 2.0.0: `setval` changes a
sequence (and `nextval`/`currval`, older, are refused with it: sequence state is not data a
governed read needs), `index_key` reads a catalog index by name, and `to_aggregate_state` picks an
aggregate by a name given as data (nothing harmful found behind it, but dispatch by a name in
a string is the class that made `json_execute_serialized_sql` a bypass); all five are listed.
The four sequence and dispatch functions are refused with a message of their own
(`_NO_QUERY_USE_REASONS`): it names what the call does and says to remove it, since "query the
catalog instead" is no next step for them.
**DuckDB's internal namespace is refused as a prefix:** any function whose name starts with
`__` (`__cast`, `__between`, `__internal_barrier`, `__internal_tablefilter_*`, and the
`__internal_compress_*`/`__internal_decompress_*` 1.5.5 already had) is refused by
`check_blacklist` without a list entry, so the next release's additions are refused too; the
error points at the SQL the function stands for (`CAST`, `BETWEEN`). Like every entry, the
name is compared in lower case after sqlglot has removed quotes and any catalog or schema
qualifier, so `"SETVAL"(…)`, `main.setval(…)` and the method form `'s'.setval(…)` are refused
alike. This is a reference list confirmed against DuckDB 2.0.0 and 2.0.1, not a completeness guarantee — DuckDB adds table functions across
releases, and a future one in any of these categories (file-reading, SQL-evaluating,
secret-revealing, introspecting, statistics-reading or state-changing) needs adding here as
it's found.

**Table functions in `FROM` are allow-listed, not just blacklisted.** `check_blacklist` refuses
any table function except the generators in `_ALLOWED_TABLE_FUNCTIONS` (`range`,
`generate_series`, `unnest`) in any FROM-item position (`FROM fn()`, `LATERAL fn()`, `TABLE(fn())`),
so a function DuckDB adds later is refused by default.
`extract_table_refs` never reports a function call as a table.

**The 2.0.1 sweep** (2026-11-21, the lock's move from 2.0.0 to 2.0.1). `duckdb_functions()`,
`duckdb_settings()`, `duckdb_keywords()`, `duckdb_types()` and `duckdb_extensions()` of both
versions, each with `httpfs` loaded, were diffed. Functions: 3,233 rows on 2.0.0, 3,327 on
2.0.1; five names new, none gone. The four new table functions are refused by the allow-list:
`parquet_page_index` (reads a Parquet file's page index, each page's min and max; also listed in
`_BLACKLISTED_FUNCTIONS` and `_READER_NAMES`, with the metadata family), `duckdb_live_query_metrics`
(the connection's I/O and memory counters; listed with the introspection functions), and
`add_grammar_extension`/`remove_grammar_extension` (switch a parser grammar extension on or off
for later statements; left to the allow-list like 2.0.0's external-resource functions). Past the
guard the lock is the layer that holds: both write the setting `active_grammar_extensions`, and
on the configured connection DuckDB refuses them with "Cannot change configuration option
"active_grammar_extensions" - the configuration has been locked" before it looks the extension
up (`test_a_grammar_extension_cannot_be_switched_once_configured`); besides, the child runs one
statement and registers no grammar extension. The fifth, the `pg_catalog` macro
`map_type_id_to_pg_oid`, is a `CASE` over type ids and stays allowed. The other changed rows are
new `TIMESTAMP_S`/`_MS`/`_NS`/`TIMESTAMPTZ_NS` overloads, stability labels
(`CONSISTENT_WITHIN_QUERY` on time-zone arithmetic), `fmod` turned from a macro into a scalar,
new options of the file readers (already refused) and a `type` argument of
`duckdb_external_resources` (refused). No new lambda-taking function (`_LAMBDA_FUNCTIONS`
unchanged), no keyword change; one type, `PARQUET_VARIANT`. Settings: seven no longer listed in
`duckdb_settings()` (`error_on_division_by_zero`, `regex_match_operator_semantics`,
`table_function_identifier_conversion`, `legacy_disable_null_type`, `delim_join_as_cte`,
`experimental_metadata_reuse`, `force_column_metadata_reuse`) but still readable, settable before
the lock and refused after it, like `lambda_syntax` on 2.0.0; `logging_storage` is now listed as
`logging_sink` (both names locked); new `http_retry_quota_throttled`,
`http_retry_throttled_wait_ms`, `parquet_can_have_nan`, `parquet_use_page_index` and
`s3_use_global_endpoint` (all refused after the lock); `allow_extension_repositories` changed as
described above. What DuckDB enforces changed once, for the better: a literal URL with a dot
segment is refused (see "Closed by DuckDB 2.0.1" under "What allow-list mode still leaves open").
Otherwise as on 2.0.0: with external access off,
`parquet_page_index` of a file outside the allowed paths is a `Permission Error`, `LOAD` of
`glue` or `legacy_parser` (new default extensions in 2.0.1) is refused, and `CREATE SECRET (TYPE
http, HTTP_PROXY …)` still succeeds on 2.0.1 (DuckDB reverted a change that would have refused it
before the release; the child refuses it as a statement that is not one `SELECT`). The function diff was
repeated with the iceberg, delta, ducklake, glue, aws, azure, avro, sqlite, postgres, mysql,
spatial, fts, vortex and excel extensions installed and loaded in a scratch environment (3,665
rows on 2.0.0, 3,816 on 2.0.1). Their new table functions (Iceberg `iceberg_partitions`,
`iceberg_schemas`, `iceberg_expire_snapshots`; Glue `glue_get_partition_response`,
`glue_repair_table`, `glue_requests`; the aws extension's `s3_*`, `s3tables_*`,
`aws_system_table(s)`, `aws_system_table_families` and `__aws__*`; `read_single_avro_file`) are
refused by the allow-list (`__aws__*` also by the `__` prefix). The readers among them,
`iceberg_partitions`, `iceberg_schemas` and `aws_system_table` (an Iceberg scan), went into
`_READER_NAMES` so the refusal says they reach data; the writing and managing ones keep the
"check the name" message, as 2.0.0's `iceberg_rewrite_data_files` and `glue_*` did. Their new
scalars (`ST_AsGrid`, `fts_analyze_pattern`, `fts_near_tf`, `ducklake_unreadable_macro_default`)
and the window functions `ST_ClusterDBSCAN`/`ST_ClusterKMeans` belong to extensions the query
process never loads; none matches the `SQL_RUNNING_FUNCTIONS` criterion. One behaviour
change touched a test: 2.0.1's profiler writes `profile.json` for a failed statement too (2.0.0
only for one that succeeded), so a query that ran out of memory without spilling leaves that file,
and nothing else, in its temp directory.

**Lambdas are re-spelled, not passed through.** DuckDB 2.0 refuses the arrow lambda
(`x -> x + 1`), so `query_rewrite._render` marks every `exp.Lambda` for sqlglot's keyword form
and the rewrite (and view expansion) hands DuckDB `LAMBDA x : x + 1`. Only the node's spelling
changes: its parameters and body are subtrees the guard checked, rendered by sqlglot like any
other expression. A lambda's body extends as far right as DuckDB can read it, so a lambda
anywhere but in the arguments of a function that takes one (delimited by `,` or `)`) is wrapped
in parentheses: sqlglot turns `mod(x -> x + 10, 4)` into the operator `% 4`, which a bare
`LAMBDA x : x + 10 % 4` would take into the body, a grouping the guard never checked
(`test_a_lambda_that_is_an_operand_keeps_its_grouping`; DuckDB refuses a lambda as an operand
either way, wrapped it refuses the checked tree; review of #284).
DuckDB parses the keyword form as sqlglot does where the arrow form diverged (`x -> x -> '$.a'`,
a lambda whose body is a JSON extract, failed to bind on 1.5.5). Probed on 1.5.5 and 2.0.0 for
casts, `::`, slices, struct literals, nested and two-parameter lambdas, `AND`/`OR`, `CASE`,
`BETWEEN`, `IN`, quoted parameters (`test_a_lambda_runs_as_the_guard_parsed_it`); a refused
function inside a lambda is refused in all three input spellings (`_FUNCTION_CALL_FORMS`).
Not every arrow is a lambda: sqlglot parses `j -> 'a'` in *any* function's arguments as one,
while DuckDB reads it as a JSON extract except in a function with a `LAMBDA` parameter
(`_LAMBDA_FUNCTIONS`: the union of `duckdb_functions()` on 1.5.5 and 2.0.0) or `COLUMNS`. So
`_parse_sql`, before any check, turns such a one-parameter arrow lambda into the JSON extract
(`_json_arrows_outside_lambda_functions`, chained arrows associated to the left as DuckDB does);
its right side is the same subtree, so the guard checks it either way, and the extract renders
as an arrow again. A lambda-taking function a later DuckDB adds and the list misses only fails
to bind (its lambda reaches DuckDB as JSON); it never runs anything the guard did not see
(review of #284).

**Lakana reads DuckDB SQL with its own parser, not sqlglot's newest reading (#415).** From
sqlglot 30.25 the DuckDB parser no longer records that a lambda was written with `LAMBDA`
(`upper(lambda j: 'a')` and `upper(j -> 'a')` became one tree, and the first ran as the JSON
extract) and reads `~`/`!~` as DuckDB 2.0's partial match. Every parse of submitted or stored
SQL text in the packages (a query, a view, a check, an asset, a row filter or column mask) goes
through `lakana_core.sql_dialect` (`parse_one`, `parse`), whose parser marks a keyword lambda
(`KEYWORD_LAMBDA` in its `meta`, which `_json_arrows_outside_lambda_functions` reads) and reads
`~` as `RegexpFullMatch`, so a query, a check and a deployed asset keep the whole-text match the
user documentation promises (`test_a_tilde_runs_as_a_whole_text_match`,
`test_a_keyword_lambda_outside_a_lambda_function_is_refused_by_duckdb`). A new parse site that
calls `sqlglot.parse_one` directly gets the other reading; use the module. sqlglot's
`lineage` is handed the parsed tree, never the text (`lineage.extract_lineage`).

`scripts/tests/test_one_sql_parser.py` scans every file under `packages/*/src` except
`sql_dialect.py`. For writing it finds any call of a method named `sql`, any use of sqlglot's
generators or of `exp.Expr.sql`, and, on a tree the same file took directly from
`sql_dialect.parse_one`, an uncalled `.sql`, `str()`, `repr()`, `format()` and an
f-string. It does not find the last group on a tree that came another way (a parameter, an
attribute, a loop over a tree's nodes, the list `parse` returns), nor `"%s" % tree`, `"".format(tree)`
or `print`, nor a tree handed to a function of sqlglot that writes it. A reviewer checks those. For
reading it resolves each name a file binds to sqlglot (any alias, any import form) and
finds: an import of `parse`, `parse_one`, `parse_into`, `transpile` or `maybe_parse` from sqlglot; a
call of one of them on anything rooted in sqlglot, through attributes and calls
(`sqlglot.Dialect.get_or_raise("duckdb").parse_one(...)`); any use of sqlglot's `Dialect`,
`dialects`, `parser` or `parsers` (so a dialect object kept in a variable, or `DuckDB().parse`,
is refused where it is reached); and every call of sqlglot's `lineage`, under any name, outside
the functions `LINEAGE_ALLOWED` names with a reason. Whether a `lineage` argument holds text
cannot be told from the source, so that rule fails closed: a new call needs an allow-list entry,
and an allowed call is still refused if it hands `lineage` a string literal or `sources=` (whose
values sqlglot parses with its own reading). It does not see dynamic access (`getattr`,
`importlib`), and it does not see sqlglot's builders that parse a string argument with sqlglot's
stock reading: `exp.to_table`, `exp.condition`, `exp.cast` (its type), `exp.DataType.build`,
`Select.where`/`from_`/`select`, `exp.alias_` and `sqlglot.optimizer.optimize`. The packages hand
those builders nodes or no SQL of a user: the generated read alias is built as
`exp.Table(this=exp.to_identifier(alias))`, a column's declared type is read by
`sql_dialect.parse_type`, and `checks.count_query` and the empty
relation pass only expressions and identifiers. A reviewer checks a new builder call by hand.

**The work of one parse is bounded, and so is the work of writing a tree.** `sql_dialect` counts
steps:

- *Reading:* every token move of a parser (`Parser._advance`) is a step. So is every node made past
  three per move (`exp.Expr.__init__`), every node a function's builder adds (`validate_expression`)
  and every 100 characters of text read again. The limit is 20,000 steps plus 50 per token
  (`read_limit`).
- *Writing:* `sql_dialect.render` is the only way the packages write a tree. Every node written is a
  step, and so are every 100 characters. The limit is 20,000 steps plus 800 per node, and from a
  million steps on 20 per node (`write_limit`): sqlglot writes some functions as a long text, so a
  wide query needs more. While it writes, sqlglot can parse text with its own parsers. Those moves
  count too, which is why the count is hooked into sqlglot's base parser and not into Lakana's
  subclass; outside work that `sql_dialect` bounds, the hooks do nothing.
- *Lineage:* qualifying columns replaces names by what they stand for, so the statement grows. Every
  node made meanwhile is a step (`sql_dialect.bounded_growth`). The limit is 20,000 steps plus 100
  per node of the statement as written, and from 500,000 steps on 10 per node (`growth_limit`).
  `lineage._require_bounded_names` first adds up the size with each alias, position and joined
  column replaced and holds it to the same limit; a name that a source supplies is that source's
  column and does not count. `lineage._require_bounded_patterns` bounds `* ILIKE`. Writing the
  qualified statement has the limit of the statement as written. The statement is qualified once for
  all its columns.
- *Looking through a statement for lineage:* sqlglot walks a tree again for each name, without making
  a node. `lineage._resolved` adds this up before anything is qualified (`_MOST_WORK`), and
  `lineage._Tracing` counts while all output columns are traced in one call (`_MOST_TRACING`). An alias
  that is searched too often refuses the statement like the limits above. Otherwise the statement is
  fine and `LineageTooLargeError` is raised: a query runs and stores no lineage (`null`, not an empty
  one; `pipeline._lineage_of`). An asset is refused at the deploy, because a manifest cannot say that
  its lineage is unknown, and a missing source would silently drop a breakage warning. No access
  decision, row filter or mask reads column lineage.
- *What queries pass on to each other:* sqlglot copies the `WITH` names into every scope and the
  sources before it into every `LATERAL`, `unnest` or `VALUES` item, looks for a free name for each
  source whose name is taken, and lists the columns of all branches again per `UNION` in a chain.
  `sql_dialect.require_bounded_scopes` adds this up in one pass and refuses the statement past
  `_MOST_SHARED`. `query_rewrite._parse_checked` (so `extract_table_refs`, `rewrite_query` and
  `expand_views`) and `extract_lineage` call it before they build a scope. It refuses, always: a list
  of table references or a rewritten statement is complete or not given at all.
- *Listing a scope's columns:* sqlglot looks upwards from each column (`Scope.columns`). While one
  list is made nothing changes the tree, so a hook on `exp.Column.find_ancestor` goes each way up
  only once. The result is the same, node by node.
- *Views:* those one query expands may hold 200,000 characters of SQL together, next to the longest
  one (`query_rewrite.MAX_EXPANDED_VIEW_CHARS`), because the expanded statement has no other limit on
  its length.

Nothing is timed, so the same SQL always gets the same answer. Past a limit `SqlTooComplexError` is
raised. It is a `RecursionError`, not a `ParseError`, so sqlglot does not take it for a failed try.
Stored text past a limit is handled as text that cannot be read: a policy stops the read, a view's or
a check's SQL is shown to nobody. A row filter, a mask or a check is also written once when it is
created, so one that could not be written at a read is refused there. Only DuckDB SQL is bounded; the
packages read no other dialect. The count relies on `Parser._advance` and `exp.Expr.__init__`, and the columns on
`exp.Column.find_ancestor` and `Scope.columns`: a sqlglot release that no longer goes through one of
them breaks it, and `test_sql_step_limit.py` fails then.

**The ambiguity gate qualifies tables, not columns.** `_require_unambiguous_references` runs
`qualify(..., qualify_columns=False)`: from 30.25 the column step refuses every unqualified
column it cannot place without a schema (a correlated subquery, a bare `VALUES` list's subquery,
a `SELECT` alias in `WHERE`), and the platform passes none. The gate's subject, one name for two
sources, is decided by the table step and `Scope.selected_sources`, which the flag leaves alone.
Over the guard-fuzzing corpus plus the guard's test statements (26,819) the gate's verdict with
and without the column step differed on sqlglot 30.24 only for twelve statements: eleven read a
column a `WITH` or a derived table lacks (DuckDB's Binder refuses them; checked by executing the
rewrites), and one was a `JOIN` without a `FROM`, which `_reject_joins_without_from` now refuses
explicitly (sqlglot renders the joined table as a column there). Diffing the guard's verdicts on
that corpus between sqlglot 30.24 on the old code and 30.31 on the adapted code found no
statement newly allowed that reaches data: `TABLE t` now parses as `SELECT * FROM t` and is
rewritten like it (row filter and masks applied; `TABLE fn()` refused as a table function), and
`SORT BY`, which 30.24 dropped silently, no longer parses; when a parse fails at the `SORT` or
`BY` of a pair of plain words `SORT BY`, `refuse_sort_by` raises `SortByError` naming `ORDER BY`
(for a query, an asset and a check). It runs only after a failed parse, and the caller re-raises
the syntax error when it does not raise, so it never lets anything through. Expanding a stored view catches `SortByError` with the syntax
errors and names the view as unreadable: the reader did not write the clause, and the hint
would tell them a fact about SQL they may not read.

**User SQL cannot reach the values the platform sets, and may not contain a placeholder
(`?`, `$1`, `$name`).** The rewriter reads each table's resolved file list — on S3, presigned
URLs of the raw files — through `getvariable('v_<n>_files')`; the query child sets each value
before the statement (`set_variables`: ``SET VARIABLE "v_0_files" = ?::VARCHAR[]``, the value
bound) and runs the statement with no parameters (`connection.sql(sql).to_arrow_reader(n)`,
the call that streams and that keeps an Arrow export in DuckDB 2; `sql()` with parameters holds
the whole result before the first batch). An incremental write's watermark is set the same way,
as `v_watermark` (`catalog.watermark.wrap_incremental`). The names are predictable on purpose:
`getvariable` and `duckdb_variables` are blacklisted, `json_serialize_plan` is blacklisted (it
plans the SQL text it is given and folds `getvariable(...)` into the plan), a `SET`/`RESET
VARIABLE` is refused as a statement that is not a read, and every placeholder is refused, so no
user SQL reads or sets a variable; the child writes a name into `SET VARIABLE` only when it is
an identifier. `query_rewrite._reject_placeholders` refuses any `exp.Placeholder`/
`exp.Parameter` node, in `check_blacklist` and again inside every parse
`rewrite_query`/`extract_table_refs` make, including a view's stored SQL. That refusal is
load-bearing: DuckDB 2.0 resolves a `$name` no parameter is bound to as the session variable of
that name, so `SELECT $v_0_files` returns the URL list on a prepared statement (`connection.sql()`
still refuses it on 2.0.0, but nothing promises that), and the placeholder rule is what keeps
the variables unreachable — never relax it
(`test_a_named_placeholder_would_otherwise_read_a_variable`). A placeholder once bound to the
rewriter's own URL list and returned the URLs as data. `executor.execute_query`/`stream_query`/`describe_query` refuse a positional
sequence outright (`TypeError`): only a name-to-value mapping is accepted.

**The number of rows a read tells the planner is a value of the platform, and only a hint.** For a
managed table the rewriter adds `explicit_cardinality = getvariable('v_<n>_rows')` to the read:
DuckDB cannot size files behind an address and otherwise plans every table as one row. The number
is the `total-records` of the snapshot that is read (`catalog.health.snapshot_rows`), counted
before any row filter. It is set as a variable and never written into the SQL, because an error
can quote the statement; `EXPLAIN` is refused and variables are out of reach, as above. A
committing client writes the summary, so the number may be wrong: DuckDB uses it to plan and
never for the rows of a result (`test_a_wrong_number_of_rows_never_changes_a_result`). A wrong
one can make a query slower or fail, never give a wrong result. One that is missing, zero or above
`LARGEST_ROW_HINT` is left out.

**A foreign commit cannot add a data file without field ids.** `commit_table` calls
`field_ids.check_added_files_have_field_ids` once, with every `AddSnapshotUpdate` of the commit,
after each manifest list is known to lie under the table's location and before anything is
applied. It opens only manifests the parent snapshot (or an earlier snapshot of the same commit)
does not have and that lie under the table's location, whatever content the manifest list claims
for them, as a read walks every manifest. It takes their `ADDED` data entries, so inherited
files, including legacy ones, are never read. It reads each footer once, eight at a time, only
for a file under the table's location (a file elsewhere is never opened, and a read refuses the
table for it). The trailer is read first and a footer above 16 MiB is refused. The check is
bounded: at most 2,000 added files per commit, and 60 seconds for all reads together
(`MAX_CHECKED_FILES`, `CHECK_DEADLINE_SECONDS`, `MAX_FOOTER_BYTES`); a commit over either bound
is refused whole (the deadline also covers the manifest reads, and a commit past the cap stops being
read at that manifest). Reads already running when the deadline passes are abandoned and end at the
storage client's own timeout (the check sets none of its own). A
manifest or manifest list (the parent's included: the limit does not distinguish what the client
sent from what it did not) is read through a stream that stops at `MAX_MANIFEST_BYTES` + 1 and
handed to pyiceberg as bytes; no separate size request exists to swap the file after (#171). A snapshot's parent is looked up only among the table's snapshots
before the commit and the earlier snapshots of the same commit; a parent that is the snapshot
itself, comes later or is unknown counts as none, so the snapshot is checked in full. A file whose
footer does not parse is refused as unreadable (422), never as storage failure. A non-Parquet entry
is reported first; otherwise the first offending file in manifest order is named with the
table. A reader's error text never reaches the caller (the log has the exception's class and
the table). A storage failure answers `StorageUnavailableError`
(503, retry), not a client fault. `append` and `write_batches` pass `own_data_files=True`:
pyiceberg wrote those files with field ids. Limits by design: a client can mark an entry
`EXISTING` in a new manifest and skip the check (the file then reads as NULL, which a policy
does not leak), field ids that match no column read as NULL, and a commit-time check cannot see
an object overwritten in storage afterwards, so it guards correctness and is no boundary
against a writer who holds storage credentials. Files committed before the check existed are
not checked; a file without field ids reads as NULL in every column. The check runs inside the
request while its database session is open; releasing it before the reads is not done.

**A query the guard cannot read is refused, never allowed.** sqlglot's parser sometimes fails
on malformed text with an error that is not a `ParseError`: a `ValueError` (a placeholder where
it expects a name) or an `AttributeError` (a node it left empty). `_parse_sql` turns these two
into a `ParseError`, so every `except SQL_SYNTAX_ERRORS` handler gives the usual syntax message
and a stored view that trips one is named, not the reader's query. Beyond them, `_fail_closed` wraps the
three entry points (`check_blacklist`, `extract_table_refs`, `rewrite_query`): any other
unexpected exception becomes a `ValidationError` ("We could not parse your SQL..."), logged at
WARNING with the exception's type and the entry point, never the SQL. No path returns normally
after an exception, so a fault cannot become an allow. `LakanaError` (so `ValidationError`),
`SQL_SYNTAX_ERRORS` and `MemoryError` pass through unchanged: the first two are the expected
refusals that callers (the pipeline's `except SQL_SYNTAX_ERRORS`) already map to a precise user
message, and a `MemoryError` is the resource limit's signal, which must not be disguised as a
syntax problem.

**No submitted query runs as a recursive query.** `query_rewrite._reject_recursive_ctes`
(in `check_blacklist` and in every `_parse_checked`) refuses a `WITH RECURSIVE` clause anywhere,
because sqlglot's scope binds a recursive CTE's name inside its base term where DuckDB reads a
real relation, and it refuses `CONNECT BY` (`exp.Connect`, plus `exp.Prior` and
`exp.ConnectByRoot`) anywhere too: sqlglot parses a hierarchical query to a plain `SELECT` and
writes the `WITH RECURSIVE` only when it renders the tree, so a keyword check on the parsed tree
alone would let a recursive query reach DuckDB. The parsed tree of a `CONNECT BY` holds no
recursive CTE, so the base-term disagreement does not arise there (its table is classified and
rewritten like any other); it is refused so the invariant holds for the SQL DuckDB is given.
Any new sqlglot syntax that renders to a construct the guard refuses when written directly
needs the same treatment.

**A submitted query holds no statement but a read, at any depth.** `check_blacklist` requires
the statement as a whole to be one of `_TOP_LEVEL_READS`: an `exp.Query` (a `SELECT`, a
`WITH ... SELECT`, a `FROM`-first query, a set operation) or a bare `exp.Values` list
(`VALUES (1, 'a'), (2, 'b')`, which DuckDB runs as a read). Every other check walks the whole
tree, so the rows of a `VALUES` list are checked as a `SELECT` list is, with the same messages:
table functions, blacklisted functions (`read_csv`, `getvariable`, `query`, `current_query`),
placeholders, statements inside, `WITH RECURSIVE` and `CONNECT BY`. sqlglot builds no scope for a top-level
`exp.Values`, so `_parse_checked` makes it `SELECT * FROM (VALUES ...) AS __lakana_values`
(its `ORDER BY`, `LIMIT` and `OFFSET` move to the `SELECT`; any other argument — an alias,
`WHERE`, `JOIN`, `SORT BY`, `FOR UPDATE`, which sqlglot attaches and DuckDB refuses there — is
refused by the allow-list `_VALUES_ARGS`) before the scope-based steps run:
the ambiguity gate, `WITH` binding resolution and the rewrite's CTEs then see the subqueries in
its rows. `_reject_statements_inside` then walks the
whole tree: a node of a statement class (`exp.DML`, which covers `INSERT`, `UPDATE`, `DELETE`,
`MERGE` and `COPY`, and `CREATE`, `DROP`, `ALTER`, `ATTACH`, `SET`, `PRAGMA`, `USE`, `INSTALL`,
a transaction, `DESCRIBE`, `SHOW`, `SUMMARIZE`, `COMMENT` and any `exp.Command`) is refused,
and so is a CTE whose body is not a query or a `PIVOT` (sqlglot reads `WITH m AS (CHECKPOINT)`
as a column named `CHECKPOINT`). DuckDB 2 executes DML inside a CTE and `extract_statements`
reports it as a `SELECT` (the query child refuses it as well, by its parse tree: "And that SELECT
writes nothing"); DuckDB 1.5 rejects it with a parser error. `_parse_checked` runs the
same walk, so `rewrite_query`, `extract_table_refs` and `expand_views` refuse it on their own.
`test_query_rewrite_guard_properties.py` nests every statement in random read shapes.

**A DuckDB error must never echo a mask or filter's own text back to a caller.** A row
filter's or column mask's restricted-subset expression is spliced directly into the
generated CTE, and DuckDB's own binder/parser errors can quote the whole rewritten
statement back verbatim under a `LINE n:` marker and a caret-marker line pointing at the
failing token. `lakana_worker.query_child.strip_duckdb_context` truncates a DuckDB exception's
text at the first such line before the child writes it as its error document, so a query that fails
inside a masked column's rewritten expression — not the mask expression itself, which is
validated at create time — never leaks that expression through `error_message`.

## What is explicitly not defended

From the threat model:

- **Hostile code in a trusted repository.** Python tasks are trusted code from a reviewed
  git repository — the trust boundary is PR review, not the runtime. Lakana is not a sandbox
  for hostile code; treating it as one would trade real usability for theatre.
  `LocalProcessRunner` runs a task as the worker's user: one instance is one trust domain, and
  everyone who may deploy Python code is trusted with everything the worker can read, and on a
  local-runner instance a holder of `MANAGE_CONNECTION` can probe what the worker host reaches
  through a connection test (see "Python tasks and bound task tokens"). `DockerRunner`
  isolates projects from each other and from the worker, not hostile code from the host:
  containers share the kernel (see "Task isolation: the launcher").
- **Inference from a model, and code in a pickled artifact (M5c2b).** An artifact is all or
  nothing: no row filter or column mask applies to a file, so a model reveals what it was trained on
  to everyone who may read it, and loading a pickle runs what the file contains. See "The artifact
  store (M5c2b)" and the threat model's "Artifacts (M5c2b)".
- **Statistical inference from aggregates.** Row filters and column masks stop direct
  reads; they do not stop someone reconstructing a masked value by cross-referencing enough
  aggregate queries.
- **A compromised platform admin.**
- **What the administrator rule does not cover (M5c2c, narrowed in M12).** `MANAGE_PRINCIPAL` lets
  its holder deactivate everyone who is not an administrator, and nothing reactivates a principal;
  `MANAGE_ENVIRONMENT` with `DEPLOY` and `RUN` binds any active service account that is not an
  administrator as a run principal, which gives data access as that account in one environment;
  grants, memberships, tokens and bindings created before the rule stay. The run-principal paths gain
  data access; none gains access to the three actions. `MANAGE_PACKAGE_INDEX` and `MANAGE_REPOSITORY`,
  each grantable on its own, can name a secret only if it is already bound to that index or
  repository, and cannot change the URL of an entry that has a bound secret without
  `MANAGE_SECRET` in the secret's environment. They never bind a secret. A refusal is recorded
  as `AUTHORIZATION_DENIED` with its reason. The residual is below, under "Package index
  credentials (M5c2c)". Under `LocalProcessRunner` a holder who also has `DEPLOY` and `RUN` still
  reads what the worker reads (one trust domain): binding stops an index manager from redirecting a
  secret, not code that runs in the worker. Under `DockerRunner` a task container holds no
  credential. See "The three actions that need the `ADMIN` role".
- **Infrastructure compromise.**
- **An external Iceberg REST client holding its own storage credentials.** Lakana's Iceberg
  REST endpoints vend no storage credentials of their own —
  `lakana_server.api.iceberg.router._to_table_response` always sets `config={}` and
  `storage_credentials=[]` — so a client that already holds a credential to the underlying
  storage by some other means reads raw files directly, with no row filters, column masks,
  or per-query grant check: Lakana's controls apply only to queries run through its own
  worker. Governed credential vending is deferred (issue #5).

What the design defends against: **credential theft is real as of M3a** — PATs and task
tokens are SHA-256-hashed, never stored in plaintext, compared via
`hmac.compare_digest`, and checked for expiry, revocation, and principal deactivation on
every request (`lakana_core.identity`). **Reading tables one is not granted is real as of
M3b** — grants on hierarchical securables, role templates, and task-token scope
narrowing (`lakana_core.grants`) now back every authorization decision. **Reading masked
columns or filtered rows is real as of M3c** — row filters and column masks
(`lakana_core.policy`) are resolved per `(principal, table)` and applied inside the
rewriter's own per-table CTE. **Envelope-encrypted secrets are real as of M3d** —
credentials can now be encrypted at rest and referenced by name instead of stored as
plaintext `storage_options`, though nothing requires an environment to adopt one; see
below. **Audit evasion is real as of M3e** — the audit log now exists and is
access-controlled; see below. Privilege escalation through side channels remains future
work.

## Row filters and column masks (M3c — shipped)

- **A listing shows current column names, and `bound`, to whoever may manage policies
  (#120).** `GET /api/v1/row-filters` and `/column-masks` (and the SDK and CLI over them) show
  a bound policy's expression and a mask's column in the names the table has now
  (`policy.shown.shown_policies`, one metadata read per table through
  `CatalogService.policy_fields(p, table_id)`, which authorizes `MANAGE_POLICY` on the instance
  itself, so a caller of `shown` cannot skip the check). That reveals the table's current column names to a `MANAGE_POLICY` holder
  who may lack `READ_TABLE`; instance-scoped policy managers already see every policy's text,
  and a name a policy uses is one they could read there. The visibility rules of the list
  methods are unchanged and no reader without `MANAGE_POLICY` gets a listing. A policy whose
  field is gone, whose ids or metadata cannot be read, or that is not bound is shown as
  written (display only; a read refuses it); `bound` is `false` for `pending` and `unbound`.
  A failed metadata read logs the error's class only.
- **A grant, row filter or column mask names its subject (M7 part 3a).** `GrantOut`,
  `RowFilterOut` and `ColumnMaskOut` carry `principal {id, name, principal_type}` and `group`
  (`api/platform/subjects.py`, one query per kind per answer), built only after the listing's
  own check has passed: `ADMIN` for grants, `MANAGE_POLICY` at instance scope for policies. An
  administrator may list principals and groups anyway. A `MANAGE_POLICY` holder without
  `MANAGE_PRINCIPAL` learns the names of the principals and groups that policies apply to;
  accepted, because that holder already writes policies by subject name and is told
  `No principal named …` for a name that does not exist, and a name comes with its type
  (`user` or `service`) only. A subject deleted since answers `null`, never an error.
- **Every policy is listed, filters combined and paged (M7 parts 7 and 8).** `GET
  /api/v1/row-filters` and `/column-masks` take every filter as optional (`principal_name` or
  `group_name`, `environment`, then `namespace`, then `table`) and page newest first, as the
  grants list does (`PolicyShowing.list_page`). `MANAGE_POLICY` on the
  instance is still asked first, before any name is looked up, so an unknown name answers 403,
  not 404, to a caller without it (`test_list_page_needs_manage_policy_first`). The answer is
  shown with one metadata read per table per page, never per row
  (`test_a_page_reads_each_table_s_columns_once`). A holder already listed every policy by
  subject or table; listing them all at once reveals nothing new.

- **Row filters and column masks are written** in a restricted expression subset
  (comparisons, boolean logic, literals, column references, and exactly two context
  functions — `current_user()` and `has_group('name')`; column masks additionally allow
  `substr`/`substring`, `||`, and `md5`), validated by sqlglot at create time
  (`lakana_core.policy.expressions.validate_restricted_expression`), so an invalid policy is
  rejected before it is ever stored. `user_attribute()` is deliberately deferred (issue
  #8) — it has no backing store yet.
- **They are applied inside the base-table CTE `rewrite_query` already builds**, not by a
  second identifier-resolution pass. The original design wording asked for a rewrite "after
  full identifier resolution — CTEs, subqueries, aliases, and `SELECT *` expansion all
  resolved first." What actually satisfies that requirement is structural: M2 already
  replaces every *base* table reference with a synthetic `__lakana_<dotted>_<sha256[:12]>` CTE
  reading only the catalog-resolved files (M3 added collision-resistance enforcement:
  `rewrite_query` refuses an alias claimed by two different dotted names, fail-loud, rather
  than silently letting the second claim win — `_cte_alias` itself is a pure derivation, not
  where the guard lives), and nothing above that CTE ever touches the raw file
  again. So masking and filtering happen exactly once, in that CTE's body — an explicit
  column list built from the table's resolved catalog schema, a masked column's projection
  swapped for its mask expression, and a `WHERE` ANDing every applicable filter. Every
  join, nested CTE, alias, and `SELECT *` above it inherits the masked, filtered rows
  automatically, because it reads the CTE's output rather than the file. The leak spec
  §6.4 warns about is closed by there being nowhere above the CTE to leak from, not by a
  resolution pass. Views (M5a) are resolved to their definitions before this rewrite:
  `lakana_core.query_rewrite.expand_views` replaces every view reference with a subquery of
  its stored SQL before `extract_table_refs` or the rewriter run, so the rewriter only ever
  sees base tables and applies their policies. A reader needs READ on the view and on every
  underlying table — views use invoker's rights, never definer's.
- **Composition fails closed.** Row filters AND together, so more filters only ever narrow
  further. Two or more applicable masks on one column collapse to `NULL` rather than
  guessing which of two independently-authored expressions should win. Policies apply to
  every role including `admin` — there is no bypass *of the rewriter itself* — and layer on
  top of `READ_TABLE` authorization, never replacing it.
- **A policy is bound to field ids, so it follows a rename and a dropped or replaced column fails
  the read closed (#120).** The table is read by field id, and a rename through the Iceberg REST
  catalog can move a name onto another column (`ssn` to `ssn_old`, `email` to `ssn`). At creation
  each column name a row filter or column mask uses (and a mask's own column) is bound to the field
  id of the one top-level field of that name (`policy.field_binding.bind_policy`; `field_ids`,
  `column_field_id`, `binding = field_ids`). On every read of an Iceberg table, `_resolve_sources`
  passes the resolver a `PolicySchema`: the fields the read projects (the checked snapshot's shown
  columns at a check) and the current schema's fields, both from the same loaded metadata, never a
  second load. `policy.field_binding.resolve_expression` is the one function every reader of a
  bound policy goes through: it maps each id to the read's name of the field (or, absent there,
  its current name) and rewrites only the `Column` nodes of the stored text to quoted identifiers;
  literals and `has_group` arguments keep their text, and a qualified column, a column outside
  the binding, or text that no longer parses refuses as `UNREADABLE_POLICY_MESSAGE`, never applied
  as written. A mask is keyed by its column's name in the read; masks are grouped without regard
  to case, so two masks on one column collapse to `NULL`. Whether a field is gone
  is judged against the **current** schema only (G2): a field the table no longer has, also when
  the checked snapshot still has it, refuses the read before the query runs
  (`PolicyColumnGoneError`, cause `invalid_query`, text `POLICY_COLUMN_GONE`, which names the
  table and the first gone column as the policy wrote it, and no data); a field the snapshot lacks
  but the table has is named by its current name and handled by the at-check rule. A dropped
  column, one dropped and added again, a non-promoting retype through `evolve_schema` and a
  set-back to a schema before the column all refuse the same way. A bound row whose ids are missing
  or not a map of names to integers (a mask without `column_field_id`, an expression key with an
  id other than the mask's own), and a row whose `binding` is neither `field_ids` nor `names`, is refused
  as unreadable (`UnreadablePolicyError`, text `UNREADABLE_POLICY_MESSAGE`), with or without a
  schema, never skipped and never applied by name; the worker passes that text through to
  the reader (it names no policy). Callers that only ask whether a policy applies (incremental
  append, the write refusal) pass no schema and get the text as written, which is enough to know
  that one applies. The health read passes no schema either: it takes the bound masks' field ids
  (`ResolvedPolicy.masked_field_ids`) and hides every name those fields have had
  (`catalog.health_read.visibility_for`, pinned by
  `test_a_bound_mask_hides_every_name_its_field_had`), or every value when one of those fields
  is gone from the current schema. A policy on an
  external table, a view or an artifact is stored as `names`, as these have no field ids; one on an
  Iceberg table is refused as unreadable, because a rename can have given the name to another column.
  Releases before 0.26 also stored `pending` and `unbound` for a policy made before the binding and
  applied it by name. That path is gone: the upgrade stops while an active one is left on a table
  that can be read (`lakana_core.upgrade_check`, see "The upgrade stops while old forms are left"),
  and one that a restored table brings back refuses every read of the people it applies to. A refused
  read shows nothing and never runs without the policy. The repair is: create the policy again for
  the column it is meant for, then revoke the old one; revoking first would leave a window without
  any policy (two masks on one column collapse to `NULL`, filters are ANDed). Pins:
  `test_pipeline_schema_evolution.py` (the follow, gone, set-back and not-bound tests),
  `test_pipeline_check_rows.py` (`test_a_check_read_before_a_swap_never_shows_the_masked_field`),
  `test_policy_field_binding.py`, `test_policy_resolver.py`, `test_upgrade_check.py`.
- **The upgrade stops while old forms are left (M12 PR 6).** `migrate.upgrade` to the head runs
  `upgrade_check.find_old_forms` before the first migration and raises `UpgradeStoppedError` when it
  finds one; `lakana-server migrate` then ends with exit code 1, so a Compose bundle starts no server
  of the new release. The check only reads (a read-only transaction on Postgres), names the tables and
  columns it reads itself instead of using this release's models, and holds a batch of rows at a time.
  It stops for an active row filter or column mask in any other state than `field_ids`, except `names`
  on a table without field ids, so a state nobody knows stops it too; for a database whose policies
  have no `binding` column yet; for a table, view, artifact or namespace name the rules of a new name
  refuse, also in a deleted environment that can still be restored; and for a current deployment that
  does not record how a table is written. The message names each object and the 0.25.0 command, never an
  expression. What can come back later is refused where it is used: a dropped table with such a name
  needs `undrop --as`, a policy that comes back unbound refuses the read, and a run of an older project
  version without `write` fails before it writes. Pins: `test_upgrade_check.py`
  (`test_nothing_masked_becomes_readable_by_the_upgrade`), `test_upgrade_check_postgres_integration.py`.
- **A write that removes or replaces a column says so; only an administrator learns of a policy
  (#376).** `CatalogService.write_batches` compares the current schema with the planned one
  (`policy.schema_change.changed_columns`: a column whose name is gone, or whose name now owns
  another field id; widening keeps the id) and reads the table's active row filters and column
  masks by `table_id` (`broken_policies`; a policy bound to field ids is judged by them: a
  column whose field the new schema still has, renamed or not, warns nothing, one whose field is
  gone warns by the name as written, and a bound row with unreadable ids falls back to the name
  rule; any other policy counts a mask's own column and its expression's, a filter its
  expression's, compared case-folded; an expression that no longer parses counts only a mask's
  own column, so the write never fails for it). Stored as kind, policy id, column and change,
  never the expression or the subject: in the `TABLE_WRITE` audit detail (`broken_policies`, a
  shown field; the audit log needs `READ_AUDIT_LOG`) and, for a write in a run, in
  `task_runs.schema_change_json` (`{"tables", "policies"}`, plus `"impact"` for a retyped column other repositories use: the metadata graph table's retype warning row) through the guard (`note_result` ->
  `record_pending` -> `_note_schema_change`), in the write's own transaction after the run context
  held again. A commit through `commit_table` that is not this service's own write
  (`own_data_files`), a maintenance commit or the set-back (an Iceberg REST client's) is checked
  the same way (`_commit_schema_change`): it records `TABLE_SCHEMA_CHANGED` (target, principal,
  `broken_policies`) in the swap's transaction and, under a task's run context, the same task-run
  note. A set-back that makes the schema before current again sets the task run's
  `schema_change_json` to NULL in its `settle` transaction, so no note, warning or notification line
  outlives the change. The task row is written for **every** write that removes or replaces a column, with
  or without a policy, so its presence is no existence signal. A non-administrator (without
  `MANAGE_POLICY`) never learns of a policy that does not apply to them (`table show` shows none;
  listings need `MANAGE_POLICY`), the asset's author included. A reader a policy applies to learns
  of it only from its effect: masked query values, the `masked_columns` of their own query's
  result (`{table, column}` per mask the worker applied; see "Preview and Defined in (M7 part
  3a)"), and the table health signals, which say per
  column that values are hidden for them (`values_hidden`, and the CLI line "Some values are
  hidden: a column mask or row filter applies to you.") because a mask or row filter applies to
  them; the hidden values would reveal that anyway. They never say which policy, nor its
  definition (pins: `test_health_read.py`, the server's `test_tables_health.py`). The run view (`schema_change_for_reader`) gives every reader the same
  `COLUMNS_CHANGED_NOTE` for such a task (it asks the reader to tell an administrator: no channel
  pushes it to one) and `policy_warnings` (id, kind, column, revoke command)
  only to a reader who `permits` `MANAGE_POLICY` on the instance; the REST, SDK and CLI output of a
  non-administrator is identical for a table with policies that do not apply to them and one
  without. A job's notification
  goes to a webhook the project chooses, not to administrators, so it is neutral too: the event
  `columns_changed` (or a line in `failed`/`recovered`) for every run that removed or replaced a
  column, naming only the table. Deploy does not warn: output columns and types are known only at
  run time. The write proceeds and reads stay fail-closed as above. Pins:
  `test_policy_schema_change.py`, `test_runs_service.py`
  (`test_a_schema_change_is_one_neutral_line_unless_the_reader_manages_policies`), the server's
  `test_runs.py` (`test_a_schema_change_shows_policy_details_only_to_an_administrator`, which
  compares a viewer's and a READ_ENVIRONMENT reader's bodies with and without a policy) and
  `test_notifications_payload.py`.
- **Grants, row filters, and column masks bind to ids, never names.** A rename or a
  drop-and-recreate under the same name cannot evade either. An `EXTERNAL` table goes
  through this same rewriter and its own row filters/column masks apply to it, confined to
  an exclusive `raw/` directory claim (`lakana_core.catalog.external_location`) — see "Query
  isolation: credential scoping, not blacklisting" above for the mechanism.
- **A managed table's location is id-suffixed, assigned only by Lakana, and immutable.**
  `ResolvedStorage.table_location` suffixes every new managed table's location with its own
  id (`<name>-<table id hex>`); `create_table` refuses a caller-supplied `location` outright
  rather than honouring or confining one; `commit_table` refuses any `SetLocationUpdate`;
  and `write.metadata.path`/`write.data.path`/`write.object-storage.path` are refused
  outright as table properties, the same as `location=`. Before running a query, the worker
  (`lakana_worker.pipeline._resolve_sources`) refuses outright to read any `ICEBERG` table
  whose own location's final path segment does not end with `-<table id hex>` — a table
  created before this scheme existed fails this check unconditionally and must be
  re-created, there is no in-place migration — and refuses any data-file, manifest, or
  manifest-list path that contains a glob metacharacter (`*`, `?`, `[`, `]`) or is not
  already `posixpath.normpath`-canonical, before checking that every one of those paths
  lies within the table's own location. See `docs/security/threat-model.md`, "Path and
  location confinement", for the full mechanism, including the residual "most specific
  owner" fallback and its known gap against orphaned or `EXTERNAL`-claimed files.
- Creating or revoking a policy needs `Action.MANAGE_POLICY`; the API is
  `/api/v1/row-filters` and `/api/v1/column-masks`.
- **A column mask is checked against the table's columns at creation, always.**
  `ColumnMaskService(session, authz, catalog)` takes the catalog in its constructor and `create`
  has no parameter to skip it, so no caller can store a mask on a column the table lacks (it would
  fail every later query of that principal). The check runs after authorization and after the view
  and artifact refusals, and reading the columns needs `READ_TABLE` on the table. A caller with
  `MANAGE_POLICY` but not `READ_TABLE` is told so, the same for every column; the order means such a
  caller is still told a name is a view or an artifact, as before. The user page is
  `docs/site/how-to/mask-a-column.md`; `test_column_masks_howto.py` keeps its messages true.
- **A row filter is checked the same way, and its columns are bare.**
  `RowFilterService(session, authz, catalog)` reads the table's columns for every column the filter
  reads (a filter that reads none does not ask, so `has_group('x')` still works on a table with no
  schema yet), compares them without regard to letter case, as the database does, and names the
  alphabetically first one that is missing. `validate_restricted_expression(kind="filter")` refuses
  a qualified column (`t.region`, `read_parquet.region`): the relation a policy runs against has no
  name to qualify by, and there is no fixed alias for the reader. Both apply at creation only;
  stored filters are never re-judged, so one that names a missing column still fails every read of
  its person closed. A column name that two columns of the table match under `casefold()` (`Maß` and
  `MASS`) is refused with `AmbiguousPolicyColumnError` (`field_binding.match_column`) rather than
  guessed; the same holds for a mask's own column. The shared reading and wording are in
  `policy/columns.py`. A column mask
  expression is refused the same way when it qualifies a column. A dotted name whose first part is
  a column of the table is worded as a struct field (the columns are read only after the
  expression turned out to hold a dotted name; unreadable columns leave the qualifier wording;
  nothing here lets an expression through). The "no schema recorded yet" message teaches the order
  table with columns, then policies, then data or grants: a table created with columns has its
  schema before any data (the dangerous order is data first).
- **No stored value in an error on a policy-bound read.** A row filter or column mask
  expression runs on every stored value, hidden ones included, and the query engine's text for a
  failure quotes the value. When a query reads at least one table with a filter or mask applied
  to the reader, a failure of the query engine, of any class (Parser, Binder, Catalog, Conversion, Out of
  Range, ...), is replaced, in full, by the fixed message of `lakana_core.policy.read_errors.policy_read_failure` (it names the
  table when exactly one has a policy). The parent does it, in `_without_the_value` of
  `lakana_worker/pipeline.py`, from the error document's text, so the query child knows nothing of
  policies; it covers ad-hoc queries, asset runs, checks and views alike, and the stored
  `error_message` and a check's `error` hold the fixed text. An internal, transient (storage, network) or out-of-memory engine failure gets the fixed text and keeps its class (the worker's log keeps the details); the out-of-memory one adds the memory advice, and the memory watchdog's own stop (`MemoryStopQuery`, told apart by class, never by text) keeps its wording. The query child's wording for a file that stores a column in another type is replaced too, because a reader's own SQL can write it, and so is the view diagnosis (`_diagnose_views` is skipped on a policy-bound read). Cancellation, timeout, a stale lease and a process ended from outside keep Lakana's own wording. A
  query that reads no policy-bound table keeps the engine's text. A new error path on a policy-bound
  read goes through the same function.
- **The reader's own SQL errors are shown, from a bind without the policy (#176).** Before the
  fixed message replaces a plain `ValidationError` with the engine's text (`Query failed: ...`),
  `_readers_own_error` in `lakana_worker/pipeline.py` binds the reader's SQL again. Each table
  is replaced by a typed empty relation of the columns the read gives the reader
  (`_bind_sources`: `CAST(NULL AS <type>) ... WHERE FALSE` through `rewrite_query`; no file, no
  variable, no row filter, no mask, a masked column at its mask's cast type), and the statement
  goes to a query child in mode `bind` (`executor.bind_query`: no prefix, no variable, no spill),
  which only makes the DuckDB relation (`connection.sql`) and never reads it, so nothing runs and
  no value exists to quote; the child applies the same one-SELECT and reads-only checks and the
  same lockdown first. Only DuckDB's `ParserException`, `BinderException` and `CatalogException`
  keep their text (`query_child.BIND_ERRORS`); any other class becomes `NOT_A_BIND_ERROR`, and
  the parent also requires the text to start with `Query failed: Parser|Binder|Catalog Error: `.
  Such an error holds only the reader's SQL and the names and types of columns the reader may
  see (the candidate bindings are the table's columns, which `table show` shows anyway). If the
  bind succeeds, fails any other way or is stopped, the fixed message stands. Not bound, fixed
  message kept: a read through a view (its columns would come from stored SQL), a CSV or JSON
  table (DuckDB infers the types while reading), a column whose mask is not type-checked or has
  no cast (its type would be a guess), a table without declared columns, a check's query of its
  rows (`check_result_id`; stored SQL), and a failure another step already replaced (a withheld
  column, a gone snapshot). The bind costs one query process, on the failure path only. Pins:
  `test_pipeline_policy_errors.py` (the hint, the policy-caused binder error, the bound text,
  the fail-closed cases), `test_query_child.py` (`bind` runs nothing; other classes; the one-SELECT, nested-write and
  outside-prefix refusals in `bind` mode too; a `read_csv` of a file outside the prefixes), and
  `test_executor.py` (`bind_query` opens nothing).
- **A read at the snapshot of a check shows only the columns the table has now.**
  The query that shows the rows of a check reads a snapshot whose schema can hold a column the
  table no longer has in that form, and the check above means no mask can exist on it. Such
  columns are shown to nobody; see "The query that shows the rows of a check" under "Checks
  and the rollback".

## Secrets (M3d — shipped)

- **Secrets use envelope encryption.** `KeyProvider` (`lakana_core.secrets.keys`) is the
  interface that wraps and unwraps a per-secret data key under a deployment's master key;
  `EnvKeyProvider` is the one implementation, backed by a single base64-encoded
  `LAKANA_SECRETS__MASTER_KEY` read once into `Settings` at startup, never from `os.environ`
  directly. Each secret's key-value bag is encrypted (AES-256-GCM) under its own freshly
  generated data key, which is itself wrapped under the master key — a fresh data key and
  nonce every time, so encrypting the same values twice never produces the same ciphertext.
- **Stored format 2 binds both layers to the row, and a row names its key.**
  `secrets.format_version` (1 or 2) and `secrets.key_id` are columns (migration `0019`).
  Format 2 is the only format written; the values' AES-GCM encryption and the wrap of the data
  key (`KeyProvider.wrap(data_key, associated_data)`) both pass the output of
  `lakana_core.secrets.crypto.associated_data` as associated data: five length-prefixed fields
  (4-byte big-endian length, then the bytes) — the context `lakana.secret.<values|wrap>.v<n>`,
  the secret's id, the environment's id, the secret's name, the `key_id`. The helper is the one
  place the bytes are built; length prefixes make two different rows' bytes never equal, and the
  purpose in the context keeps the two layers from standing in for each other. **Never add a
  mutable column to it** (a rename would then need the master key; there is no rename today —
  if one is added it must decrypt and re-encrypt). `key_id` is
  `KeyProvider.key_id`: for `EnvKeyProvider` `env:` plus 8 bytes of
  `HMAC-SHA256(master key, "lakana.key-id.v1")` in hex, one-way. For someone who can read the
  database it is no offline-guess oracle beyond the one every stored `wrapped_data_key` already
  is; someone who may only list secrets never saw a wrapped key, so it relies on a full-entropy
  master key (`lakana bundle init` makes one).
- **A format-1 row (written before `0019`) is refused unless `LAKANA_SECRETS__ACCEPT_FORMAT_1`
  is on, and is written as format 2 whenever the secret is created or rotated.** The setting
  (`SecretsConfig.accept_format_1`, boolean, default false, only `true`/`false`/`1`/`0`) is process
  configuration, outside the database: `format_version` is a column of the row, so a check on it
  alone cannot tell an old secret from an old-format triple pasted onto a format-2 row by someone
  with database write access. The server and the worker build their `EnvKeyProvider` with the
  setting (`accept_format_1=`); all five decrypt sites pass `key_provider.accepts_format_1` to
  `decrypt_secret_row`, and `decrypt_secret_values` raises `LegacyFormatRefusedError` for format 1
  before anything is unwrapped or decrypted (the crypto module never reads the environment). The
  migration cannot re-encrypt (it has no master key); it labels old rows format 1 with the bare key
  id `env`. A version above the highest known is refused (`SecretFormatError`, "written by a newer
  Lakana, upgrade"), never guessed. **Downgrade attack:** setting a format-2 row's `format_version`
  to 1 reads nothing by default, and with the setting on the unbound read fails authentication on
  both layers. **With the setting on, the binding is weakened:** any old-format ciphertext ever
  written under this master key (a live row, a backup, an earlier copy) is accepted on any row, and
  the row's `key_id` is ignored; the server and the worker each log one WARNING at start-up saying
  so, and one WARNING names each format-1 row that is refused. Rotating a secret to format 2 does
  not retire its old format-1 triple; only turning the setting off does. **Accepted residual:**
  nothing counts rotations, so an older row of the *same* secret restored by someone with database
  write access still decrypts (a counter in the same row would be replayed with it).
- **Every decrypt goes through
  `decrypt_secret_row(secret, key_provider, environment_name=..., accept_format_1=...)`**
  (`StorageResolver`, `lakana_worker.deploy.resolve_credential`); it takes the binding from the
  row, so a caller cannot pass the wrong one. A failing row (altered, moved, malformed, wrong master
  key) raises `LakanaError` naming the secret, saying it could not be decrypted, to put back the key
  if `LAKANA_SECRETS__MASTER_KEY` was changed, and otherwise to restore it or set it again — never
  which bound field differed, never key material, whichever exception the cryptography raised
  (`InvalidTag`, `UnwrapError`, `ValueError` for a field of the wrong size). It logs one WARNING
  with the secret's id, `format_version`, `key_id` and `configured_key_id`: for a format-2 row,
  differing ids mean the wrong master key; equal ids mean the row was altered or moved. A missing
  master key keeps its own message. The migration's downgrade deletes format-2 secrets (the
  previous release cannot read them).
- **`SecretService` enforces write-only through a crypto/service split, not a check.**
  `lakana_core.secrets.crypto` holds the only encrypt/decrypt functions and takes no session
  or principal; `SecretService` (`create`/`list_for_environment`/`rotate`/`revoke`, each
  behind `Action.MANAGE_SECRET`) calls only `encrypt_secret_values` — decryption is
  structurally unreachable from any principal-facing method, not merely unexposed by one.
  `decrypt_secret_row` is called in exactly five places (inventory:
  `lakana-worker/tests/test_secret_use_sites.py`): `StorageResolver` (storage
  credentials), `lakana_worker.deploy.resolve_credential` (a repository's git credential,
  M5b), which reads only the deploy's own environment's secret scope and hands the plaintext
  straight to `lakana_worker.git`, and `lakana_worker.index_credentials.resolve_index_access`
  (the credential of a registered package index: at deploy, to check that the secret exists
  and holds a password, and when a project's environment is built; the plaintext lives in the
  returned `IndexAccess` objects, which hide it in `repr`, and, during a build, in the build's
  environment mapping, in the process environment of the launcher and of uv, and in the output
  redactor's list of values), `lakana_worker.notify` (the fourth: a job's webhook, below), and
  `lakana_core.connections.fetch.connection_secret` (the fifth: a connection's secret, for a running
  task's fetch and the worker's redaction; see "Connections and the run-time credential fetch (M6)").
  The fourth reads the secret named by a delivery row in the row's own environment, **only for
  one attempt**: the URL and the signing key live in local variables of `_prepare` and the
  request object (whose `repr` hides them), and go out of scope when the attempt is recorded.
  The send runs with no database transaction open.
- **`StorageResolver.for_environment` is the one decrypt-and-merge retrofit.** When an
  environment's `storage_secret_ref` is set, it decrypts the referenced secret and merges
  the plaintext values into `config.options`, winning over any same-named plaintext option
  already there — a secret must never be silently shadowed by a stale plaintext value left
  over from before it was configured. A dangling `storage_secret_ref` (revoked or missing)
  fails closed with `NotFoundError` rather than falling back to plaintext-only options.
- **Config and storage reprs redact secret values.** Because a decrypted secret can
  end up in `StorageConfig.options`, its `repr`/`str` mask every option value
  unconditionally (`__repr_args__`), never just ones matching a secret-looking key name;
  `scheme` and `root` stay visible. `DatabaseConfig.url` reprs with its password hidden via
  `sqlalchemy.engine.make_url(...).render_as_string(hide_password=True)`, falling back to
  full redaction if the URL doesn't parse. `SecretsConfig.master_key` is a `SecretStr` (read it with `master_key_text()`) and reprs as `***` when
  set, `None` when unset. Both `lakana_core.config.Settings` and `lakana_server.settings.Settings`
  inherit this through their nested fields with no override of their own — pydantic's default
  repr calls each nested model's own `__repr__`. `hide_input_in_errors=True` on
  `DatabaseConfig`, `SecretsConfig`, and both `Settings` models keeps a `ValidationError` from
  a malformed `url`/`master_key` from echoing the bad value back in its message.
  `ResolvedStorage`'s repr needs no override of its own: it is a plain dataclass, so it
  inherits `StorageConfig`'s redaction through its `config` field, and neither
  `Storage`/`FsspecStorage` nor pyiceberg's `FileIO` override `__repr__`, so both print only
  a default, identity-only object repr. `.options`, `.url`, `.master_key`, and
  `model_dump()` are unaffected — only the string representations are redacted.
- **`CatalogService.update_environment_storage` closes a confused-deputy gap.**
  Attaching a `storage_secret_ref` to an environment requires `Action.MANAGE_SECRET` on that
  environment *in addition to* the instance-scoped `Action.MANAGE_ENVIRONMENT` the rest of
  the method authorizes against — otherwise a principal who can manage environment storage
  in general but not this environment's secrets could point it at a secret they have no
  authority to read and have the platform decrypt it for them on every query.
- **`create_environment` and `update_environment_storage` require instance-scoped
  `MANAGE_ENVIRONMENT`, never environment-scoped.** An environment-scoped grant — even one
  for a name that does not exist yet — must never be enough to create an environment or
  repoint an existing one's storage root. `delete_environment` still accepts
  environment-scoped `MANAGE_ENVIRONMENT`, since deleting an environment you already
  administer is not the same privilege as creating or re-rooting one. `restore_environment`
  authorizes the same right, but the deletion revoked the environment's own grants, so in
  practice only an instance-level holder (an administrator) restores one (#213).
- **`delete_environment` refuses while a repository is deployed** (`ConflictError`, 409; M5c1):
  a run start locks the deployment pointer, then the environment row; the delete's cascade locked
  them the other way round and the two deadlocked on Postgres (40P01). The delete now locks the
  environment row first (re-read with `populate_existing`, so protection is checked on the locked
row; a row a concurrent delete removed is a 404) and only reads the pointers, so no wait cycle
exists. The 409 names the deployed repositories; undeploy each first.
- **`Environment.is_protected` is enforced.** Both `delete_environment` and
  `update_environment_storage` raise `ValidationError` (422) when `env.is_protected` is
  set, before making any change. Since M5c1 the flag also locks writes down (see
  "Protected-environment write lockdown"). The only way to change the flag once an environment
  exists is `CatalogService.set_environment_protection`, exposed as `PATCH
  /api/v1/environments/{name}` with body `{"is_protected": bool}` and gated by the same
  instance-scoped `MANAGE_ENVIRONMENT`.
- **A deleted environment is a row with `deleted_at` (#213).** See "Deleting an environment"
  above: its tables are tombstones, it is hidden from every lookup by name, and its name stays
  taken until the sweep removes the row.
- **All four environment operations are audited.** `create_environment`,
  `delete_environment`, `update_environment_storage`, and `set_environment_protection` each
  record an `AuditEvent` (`ENVIRONMENT_CREATED`/`ENVIRONMENT_DELETED`/
  `ENVIRONMENT_STORAGE_UPDATED`/`ENVIRONMENT_PROTECTION_CHANGED`) in the same transaction as
  the change itself — including an `options` rewrite made while a `storage_secret_ref` is
  already attached. `ENVIRONMENT_CREATED`'s `detail` is `{"storage_root", "is_protected"}`;
  `ENVIRONMENT_STORAGE_UPDATED`'s is `{"options_keys", "secret_ref_set"}` — never option
  values or the secret reference's own value.

### A deploy key the server makes (M7 part 2)

`lakana repo deploy-key NAME` (`POST /api/v1/repositories/{name}/deploy-key`,
`lakana_core.projects.deploy_keys.DeployKeyService.generate`) makes an SSH deploy key for an ssh
repository with confirmed host keys. Each line below is pinned by a test in
`packages/lakana-core/tests/test_deploy_keys.py` or `packages/lakana-server/tests/test_deploy_key_route.py`.

- **One key pair per environment (R1).** Each environment's secret holds its own ed25519 key
  (`Ed25519PrivateKey.generate()`, OpenSSH PEM without a passphrase); making one never reads or
  changes another environment's key, and the server never decrypts a key to copy it: nothing
  new decrypts a secret. A call makes a key only where none
  exists; `--env E --replace` replaces the named environments' keys, and `--replace`
  without `--env` is refused.
- **The private key never leaves the write (T1).** It exists in plain text only inside
  `generate_deploy_key` (`DeployKeyPair.private_key` is `repr=False`) and the
  `insert_secret`/`rotate_values` encryption. The answer, `RepositoryOut.deploy_keys`, every
  audit event and the logs carry the public key at most; the T1 test looks for every PEM body
  line and the base64 of the raw seed in the answer, each audit detail, the captured log and the
  OpenAPI document, also when the third environment's write raises (M7).
- **Written only where the caller manages secrets (T5, I4, M11).** By default the environments
  where `permits(MANAGE_SECRET)` holds get a key and the others are `skipped`; a named
  environment goes through `authorize` (a recorded denial); none at all is a recorded denial
  naming `MANAGE_SECRET`. Rows of the name in an environment the caller cannot manage are not
  written and do not stop the call. A new `--secret` name that would leave an environment the
  caller cannot manage on its old key is refused as a recorded denial naming that environment.
- **Decided under locks, all or nothing (T5, I1, I2).** Inside `refuse_concurrent_change` the
  repository row is locked (`RepositoryService.lock`), then every secret of the name in every
  environment, revoked ones included, `FOR UPDATE OF secrets` with `populate_existing` (the
  order `require_secret_management_for_url_change` takes). Before the first write each
  environment to write is checked: a revoked row, a row that is not a live key made for this
  repository's id (unbound, bound elsewhere, a hand-made secret, a key of a removed repository
  of the same name), and a name its storage or a webhook uses each refuse with `ConflictError`
  naming the environment and `--secret OTHER-NAME`. Any error after the first write rolls the
  session back; the commit's `IntegrityError` becomes a fixed-text `ConflictError`. A
  repository that names a secret Lakana did not make is refused (`--clear credential_secret`
  first).
- **A made key stays with its repository (I5 (a)).** `secrets.generated_for` (migration
  `0074`) holds the repository's id and `secrets.public_key` the public half.
  `SecretService.bind` refuses to move such a secret to any other use and `rotate` refuses to
  change it (only `--replace` does); `revoke` stays allowed. So a person who manages secrets in
  one environment cannot route a key to a task-readable connection; the docs tell the reader to
  keep the deploy key read-only at the git host.
- **What is shown (M8).** `RepositoryOut.deploy_keys` lists the live keys made for the
  repository and named by its current `credential_secret`, only in environments the reader may
  read (`permits(READ_ENVIRONMENT)`, unaudited): naming another secret drops the list.
- **Step-up and audit (T6, T7, M6).** The route steps up (`require_step_up`) after
  `MANAGE_REPOSITORY` on the instance; no task token may call it (`MANAGE_REPOSITORY` is not a
  task-token action) and a CI token only deploys. `DEPLOY_KEY_GENERATED` records
  `repository`, `secret`, `made` (environment → fingerprint), `kept`, `replaced`,
  `skipped` and `previous_credential_secret`, never a key; `REPOSITORY_CREATED` and
  `REPOSITORY_UPDATED` (when `ssh_known_hosts` changes) record `host_key_fingerprints`.

**Residuals.** Who may add a key at the git host decides what it may do there: Lakana cannot see
whether write access was ticked. A key revoked in Lakana keeps working at the host until it is
removed there; the how-to's "Replace a leaked key" starts with the host for that reason.

## Package index credentials (M5c2c)

A project's lock may name the URL of a registered package index (`lakana index create`, which
needs `MANAGE_PACKAGE_INDEX` on the instance: the `ADMIN` role has it, and it can be granted as a
single action). The index may have a
`credential_secret`: the name of a secret with `username` and `password` in each environment
that uses it. User reference: `docs/site/reference/package-indexes.md`; how-to:
`docs/site/how-to/private-package-index.md`.

- **A secret has one use, and only `MANAGE_SECRET` binds it.** A secret is bound to a named
  package index, a named repository, a connection of its own environment (migration 0049), or its
  own environment (storage and webhooks); the
  use is `secrets.use_kind` and `secrets.use_target_id`, and the CHECK `ck_secrets_use_consistent`
  (migration 0035, widened by 0049) keeps the pair unset together, environment-only, or kind plus
  id. The one exception for connections (S1): `MANAGE_CONNECTION` may create a new secret born
  bound to its connection (`<name>-connection`), set that secret's values again, or keep the
  secret already bound; naming any other secret, or a change `moves_secret` reports (address,
  weaker TLS, CA certificate, `auth`, `api_key_in`) without new values, also needs
  `MANAGE_SECRET` (`lakana_core.connections.service`). A connection keeps one bound secret: taking
  a secret (in `ConnectionService`, or `SecretService.create`/`bind` with a connection use, which
  also set `Connection.secret_id`) unbinds every other one bound to it, and clearing its secret or deleting it unbinds
  them (unbound, so only `MANAGE_SECRET` binds them again). `lock_entry` refuses a connection of
  another environment than the secret's. A bind that moves a secret away from a connection empties
  that connection's `secret_id` (both connections locked by id before the secret, so two moves in
  opposite directions do not deadlock; a deadlock or serialization failure that still happens is a
  409 to retry, `db.refuse_concurrent_change`), and a `secret_id` whose secret is not bound to that
  connection counts as no secret. A secret is refused for a connection that takes none. The five places that decrypt a secret
  for an index, a repository, storage, a webhook or a connection check the use first and refuse another one,
  with the command that moves it (a connection's: `connections.fetch.connection_secret`, which
  answers "no secret" instead, see "Connections and the run-time credential fetch (M6)"). `MANAGE_PACKAGE_INDEX` and `MANAGE_REPOSITORY` are not
  `MANAGE_SECRET`: their holder can name only a secret already bound to that same entry, and
  cannot change the URL of an entry with a bound secret, whatever credential it names at that
  moment (`require_secret_management_for_url_change`). Counting references to decide whether a
  secret may be bound cannot be made safe: a manager can lower the count and then redirect the
  secret. So a manager never binds. A holder of `MANAGE_SECRET` in the environment binds an
  unbound secret in one step by naming it on `index create|update` or `repo create|update`, or with
  `lakana secret bind`, or by creating the secret with its use; a secret the environment uses
  for storage or webhooks is refused when anyone names it from an index or repository, with the
  command that moves it on purpose. Every refusal is recorded as `AUTHORIZATION_DENIED`, with
  a reason (`secret_not_bound_to_entry`, `secret_bound_elsewhere`,
  `secret_used_by_environment`, `url_moves_bound_secret`) in its detail; the denial is written
  after the transaction is rolled back, so no half of a bind survives it. Migration `0034`
  binds a secret that exactly one entry names and leaves the rest unbound. Residuals: an unbound
  secret keeps serving its environment's storage and webhooks; a webhook in a `lakana.yaml`
  that was never deployed is invisible to the migration (and never runs). `MANAGE_REPOSITORY`
  follows the same rules for a repository's `token`. A bind records the target's URL in the
  `SECRET_BOUND` detail and prints it, because binding approves the URL the entry has then;
  the environment's storage secret cannot be bound to an index or a repository
  (`SecretService.bind`). Where the storage secret goes is guarded the same way (#134): while an
  environment has a `storage_secret_ref`, `update_environment_storage` changes `storage_options`
  (any key; none is judged safe) only with `MANAGE_SECRET` in that environment besides the
  instance-scoped `MANAGE_ENVIRONMENT`; the refusal is `AUTHORIZATION_DENIED` with reason
  `storage_options_move_secret`, written after the rollback. The environment row is locked for
  the check, so an attach that runs at the same time is seen. Options equal to the stored ones
  need no extra right (nothing moves). Attaching a secret records `approved_options` (`s3.endpoint` without userinfo, and `s3.region`; no
  other option, an explicit small list; a proxy or non-S3 endpoint key is not recorded) in the
  `ENVIRONMENT_STORAGE_UPDATED` detail, because it approves the options then. The Compose `setup`
  attaches `seaweedfs-s3` in one `PATCH` together with the bundle's own options, so the secret
  never lands on options someone else set (delete, recreate with another endpoint, restart ends
  on the bundle's endpoint); a `dev` at the bundle's root has its options reset that way. The storage root and scheme cannot change after creation,
  and creation sets no secret; changing `secret_ref` already needs `MANAGE_SECRET`. Without `DEPLOY` a holder of
  `MANAGE_PACKAGE_INDEX` can only stop projects (`index update --url`, `index delete`). Trust
  domain: under `LocalProcessRunner` a holder who also has `DEPLOY` and `RUN` still reads what the
  worker reads (one trust domain): binding stops an index manager from redirecting a secret, not
  code that runs in the worker, and becomes a boundary against such code only with the container
  runner.

- **The invariant, which the tests pin:** a credential is offered only to the host (and port) of
  the registered index's URL, whatever the project's files say; it is never in the project's
  directory, never in the environment or the files of the task's own process, and never in a log
  line or an error.
- **The mechanism.** The worker defines the index itself, in `UV_INDEX`, with the credential
  inside the URL (`index_credentials.py`); uv binds a URL credential to scheme, host and port.
  Two alternatives were probed against the real uv and rejected. A `.netrc` in the build's `HOME`
  matches the host name only, so another port of the same host receives the credential when it
  challenges. `UV_INDEX_<NAME>_USERNAME` and `_PASSWORD` for the project's index name are sent
  whenever `pyproject.toml` points that name at another host, unasked. The probe's ten hostile
  layouts never reached the other host with the worker-defined `UV_INDEX` form
  (`test_index_credentials.py` pins it, and `test_venvs_private_index.py` pins the argv and the
  environment).
- **Who can read the credential:** the worker while a build runs, and any code that runs inside
  the build. A build with a credential runs `uv sync --no-build`, so no package's build script
  runs and only uv itself holds it. A package without a wheel fails the build with a message.
- **The lock check keeps an unknown host out; the build holds the invariant without it.** The
  lock check (`lockfile_issues`, `source_issues`) refuses an index that is not registered, at
  deploy and again before every execution. It names indexes, not download hosts: a wheel's URL
  in the lock may point at another host, and no credential is sent there. If the check were
  bypassed, the worker still offers a credential only to a registered index's own scheme, host
  and port.
- **The worker ignores a project's `[tool.uv]` settings** when it builds (`uv sync --frozen
  --no-config`): they shape the lock on the author's machine only. It still reads the lock and
  the index definitions in `[[tool.uv.index]]`.
- **What a registered URL may be** (`normalize_index_url(url, credential=…)`, the one rule for a
  URL and whether a credential is bound): printable ASCII, no backslash, a
  plain DNS name or a canonical IP literal as host, path segments of letters, digits and
  `- . _ ~ + @`, no percent sign, space or dot segment, `http` only for loopback. Six hosts of
  the public index are refused in every case; `test.pypi.org` is accepted without a credential
  and refused with one, so none of the seven ever receives a credential. A form outside this (a
  percent sign or a space in the path, an underscore in the host) is not supported: it cannot be
  registered, and a lock that names it is refused. `PackageIndexService.create` and `update`
  call the rule with the URL and the credential the row will have, and `resolve_index_access`
  calls it again for a row with a credential before it reads the secret: a stored row that
  fails (a row written straight into the database) raises `IndexCredentialError` with its own
  message, at deploy and before a build, and no build runs without the credential.
- **`resolve_index_access` is the third decrypt site** (see "Secrets"). It runs when an
  environment is built and at deploy, where only the existence and the usable `password` are
  checked and the plaintext is dropped. A cached environment reads no secret.
- **`explicit = true` is required** for a registered index declared in `pyproject.toml`, so a
  public package of the same name cannot replace one of the index's packages. It is checked at
  deploy and before every execution.
- **The name rule is for a deploy only.** A `[[tool.uv.index]]` table with a registered index's
  name and another URL is refused at deploy (`lockfile_issues(deploying=True)`), so that an
  author is not misled. It is not applied before an execution (`source_issues`, and
  `lockfile_issues(deploying=False)`), and never to a table whose URL is a local folder: nothing
  at build time depends on a name (the worker's entries are `lakana-registered-N`), and a
  deployed project must not stop because an administrator later registered a name it uses.
- **Residuals:** see "Private package indexes (M5c2c): residuals" in
  `docs/security/threat-model.md`. In short: under `LocalProcessRunner` a task can read what the
  worker reads: a concurrent build's credential in `/proc/<pid>/environ` of the uv process, and
  the private wheels in the uv cache and in cached environments (one trust domain; under
  `DockerRunner` a task container sees no build and no cache); under `LocalProcessRunner` the key
  of a built environment has no environment in it, so an environment built with one environment's
  credential serves the same lock in another (the deploy check still requires the secret there;
  under `DockerRunner` the key holds `environment_owner`, the repository and the environment); an index that serves its files from another host that
  asks for the credential is not supported (the build fails and is retried, with no advice in the
  message); the worker's shared uv cache
  serves a private wheel to another project whose lock names its URL and hash (when the index
  marks its files as fresh), without asking the index; the index's files must be on its own host
  and port; an author who locks a public package by mistake still ships it; an administrator who
  registers an index trusts its packages with whatever a task may do.

## Connections and the run-time credential fetch (M6)

`GET /api/v1/tasks/self/connections/{name}` (`lakana_server.api.platform.task_connections`,
decision in `lakana_core.connections.fetch.fetch_for_task`) is the only route that returns a
secret's values, and the only way a secret reaches a Python asset (#23). User reference:
`docs/site/reference/connections.md`, "How a task gets its credential".

- **Check order, and why.** (1) the caller is a bound task token (`TaskScope.bound`), else 403
  `only a running task can fetch a connection` (`not_bound`: a PAT, a REST-minted task token, a CI
  token); (2) `name in bound.connections`, else 403 `` connection `NAME` is not declared by asset
  `ASSET` `` (`not_declared`); (3) the token's environment has a connection of that name, else 403
  `` connection `NAME` is not in environment `ENV` `` (`not_in_environment`). Declaration is
  judged before existence, so an undeclared name answers the same whether or not a connection of
  that name exists, in this environment or another: no existence oracle. A malformed name is just
  an undeclared one (the path parameter caps it at 63 characters, a 422 before the service). There
  is no 404 on this route.
- **An ended or re-claimed attempt is a 401, not a 403** (ruling 2026-10-24). Authentication
  resolves `bound` from the database on every request (`resolve_task_token_scope`), and a token
  whose task run is not `RUNNING` with its claim, or whose run ended or is being cancelled, does
  not authenticate at all. So it never reaches `fetch_for_task` and leaves no
  `CONNECTION_CREDENTIAL_REFUSED` row (the failed authentication is audited as any other).
  `BoundTask.connections == ()` (an asset that declares none, or a manifest value that cannot be
  read, `connections_readable=False`) refuses every name as `not_declared`.
- **Audit.** `CONNECTION_CREDENTIAL_FETCHED` (`connection`, `environment`, `repository`, `asset`,
  `run_id`, `task_run_id`, `attempt` = the claim counter; `reason` when no secret was sent) is
  added in the same transaction and committed before the route returns the body.
  `CONNECTION_CREDENTIAL_REFUSED` (the fields known, plus `reason`) is committed through the
  process's `DenialAuditLimiter` (action `FETCH_CONNECTION:<reason>`, so the first refusal of each
  reason is recorded rather than folded into an earlier kind), so a task asking in a loop is
  refused every time but recorded at the limiter's rate; a suppressed one is logged at INFO with
  `reason`, `connection`, `asset` and `task_run_id`. No detail holds a value; `connection`,
  `asset` and `attempt` are `SHOWN_FIELDS`.
- **The secret only through `require_use`.** `connection_secret` loads `Connection.secret_id`,
  treats a missing or revoked secret as none, calls `require_use(session, secret,
  SecretUse.connection(row), environment_name=...)` and only then `decrypt_secret_row`.
  `SecretUseRefused` (a `secret_id` whose secret is now bound elsewhere), and `require_use`'s
  `ValueError` (a stray `secret_id` into another environment), become `secret: null`
  with `reason: secret_not_bound` and a warning naming the connection, never a 422 that would name
  the secret and a bind command to the task. A decryption failure becomes `secret: null` with
  `reason: secret_unreadable` (`decrypt_secret_row` logs why, without a value). The S1 binding
  rules above decide which secret that can be; their tests are in `test_connection_service.py`,
  and `test_connection_fetch.py` pins that a moved or revoked secret is never sent.
- **A run that failed on a connection (#705).** `ConnectionOut.last_run_failure` names a run, a
  task and a time, nothing of the run's message. `ConnectionService._run_failures` asks the runs'
  own rule (`run_readers`: `RUN` or `READ_ENVIRONMENT`, `authorize_run_read`'s rule, in one
  `permits_each` batch that audits nothing) and leaves it `null` for an environment whose runs the
  caller may not read, so a connection never shows a run its reader cannot open; today every
  connection reader holds `READ_ENVIRONMENT`, so the two agree, and the check keeps them so if
  either rule changes. The failures are matched by environment and name through the connection
  row (`runs.connection_failures`), so another environment's connection of the same name never
  lends its runs. The name comes from the task's result record, which the asset's code writes:
  the worker keeps it only for a connection the asset declares, so an asset can mark at most its
  own connections, which its code reads anyway.
- **What a reader sees of a test.** `last_test` on a connection answer (`ConnectionOut`, every
  route that answers one, and `GET /api/v1/connections`) carries `state`, `outcome` and
  `finished_at` for anyone with `READ_ENVIRONMENT`. Its `message`, `id`, time requested
  (`created_at`) and `requested_by` are absent, not `null`, for a caller without
  `MANAGE_CONNECTION` on the environment: `ConnectionService._view` leaves them unset, and the
  routes answer with `response_model_exclude_unset=True`, so a field cannot come back as `null`
  by default. Why: the message can name paths under an ingestion root, the hosts and ports the
  worker reached and the server's own words (threat model, "Malicious or compromised task
  code"), while the outcome is a fixed word whose cause and next step are public
  (`docs/site/reference/connections.md`). Test all
  (`POST /api/v1/environments/{env}/connection-tests`) is the same probe once per connection of a
  page: it needs `MANAGE_CONNECTION` and no passkey touch, as a single test does, and writes the
  same `CONNECTION_TESTED` events (`state: queued`) per connection it queues; a stuck test it
  closes first (open over 10 minutes) also writes one, `state: done` and `outcome: failed`, as
  `ConnectionTestQueue.close` records it for the test's requester; a connection with an open test
  under 10 minutes old gets that test back and writes nothing.
- **The Connections form keeps a secret's values out of the page (M7, #728).** Add connection
  and Edit never hold a typed value in React state: each value field (a connection's password,
  key or token, and each `tcp` key's value) is an uncontrolled `type="password"` input
  (`SecretFields`'s `PasswordField`), read through `useSecretInputs().read` only when Save builds
  the create or the update, since React copies a controlled input's value into its `value`
  attribute, a password field's too, where `outerHTML`, a DOM snapshot or a CSS attribute
  selector would reach it. The `tcp` rows hold only their id and name; a `gcs` key read from a
  file goes straight into its field. The inputs have no reveal and no `name`, and
  `autoComplete="new-password"` with `data-1p-ignore` and `data-lpignore`: `new-password` stops
  the browser filling a saved password in (browsers ignore `off` on a password field); a browser
  or a password manager that ignores these hints may still offer to save a typed value. The
  values go only in the one request's body, never in the address, storage, a log or an error. A
  refused save keeps them as typed (the fields stay mounted); leaving the form drops them with
  the fields. On Edit, Keep (the default) sends no value and names the bound secret without its
  values; an optional field left empty is never sent. Pins: `ConnectionForm.test.tsx` (`a secret value never
  leaves its field`: the page's `outerHTML`, every attribute, the text, the address, both
  storages and every console call, after a 422 and after a success, on Add, for `tcp` keys and
  on Edit) and `e2e-server/connections.spec.ts` (the password nowhere on the page after the
  create).
- **The answer.** `TaskConnectionOut` carries the settings with a `ca_certificate` in full (the
  helper needs it) and `endpoints` from `connections.endpoints.endpoints`, the list the worker's
  egress grants and the binding's audit `url` use too. `Cache-Control: no-store`,
  `Pragma: no-cache`. The access log is uvicorn's request line and status; no body is logged
  anywhere (`test_task_connections.py` checks `caplog` and `capfd` for the value).
- **Redaction on both sides.** Both sides list the same forms of a value (the worker also hides
  the 4+-character forms of a value shorter than 4 characters; the harness's `register_secret`
  ignores such a value entirely):
  `lakana_core.secrets.forms.secret_forms` (worker) and its SDK copy
  `lakana.context.secret_forms` (harness; the SDK cannot import core), compared by
  `lakana-worker/tests/test_secret_forms_parity.py`: raw, `repr`, JSON with and without
  `ensure_ascii`, `quote` (default and `safe=""`), `quote_plus`, the `repr` of the UTF-8
  bytes (each `repr` under both quote choices, since a dict's repr of a JSON body quotes with
  `'` and escapes an apostrophe), and each JSON form again inside a `repr`, as bytes and
  JSON-encoded twice, each at least 4 characters. The harness's `_mask` masks every occurrence
  of every form as spans and joins overlapping or touching ones (`abab` in `ababab` → `***`).
  A value that cannot be written as UTF-8 (a lone surrogate) has no forms:
  `secrets.forms.require_text` refuses it at every create and rotate (and in
  `check_secret_values`), 422 naming the key only, and the worker fails a task whose stored row
  holds one, permanent, naming `lakana connection update`. Not covered: shorter values, other transformations
  (base64, slices), and derived values (an OAuth2 access token) unless a helper registers them:
  `lakana.ingest._http` registers the basic-auth header value, each OAuth2 access token when it
  arrives, and `base64("user:token")` of the egress proxy URL that httpx sends as
  `Proxy-Authorization`. It binds the credential to the base URL's origin twice: `ConnectionAuth`
  refuses another origin once per `send`, before an OAuth2 token is fetched, and `OwnOrigin`, the
  client's transport, refuses every request httpx sends there, a followed redirect included
  (httpx strips only `Authorization` on such a hop; an API key header would go along).
  The harness (`lakana.ingest._connections.fetch`) registers every value with
  `lakana.context.register_secret`; `lakana.runner._mask` replaces
  them (longest first) with the token in the failure record's `message` and `error_type`, in the
  trace on stderr and in `_clean`. `main` clears the state and the fetched connections only after
  the record and the trace are written. The worker decrypts the declared connections' secrets
  before minting the token (`python_tasks._connection_secrets`, the same `connection_secret`) and
  adds them to `secrets_to_hide` of both runners (`PythonTask.hidden`, never sent to the task, not
  in `repr`), so `OutputRedactor` masks them in the captured log, split across writes too, and in
  the record's message. A worker that cannot decrypt an active secret of a declared connection
  (no master key, or another key than the server's: `secret_unreadable`) fails the attempt
  before minting the token, permanent, `NO_RUNTIME`, naming the connection and
  `LAKANA_SECRETS__MASTER_KEY`: the server would otherwise hand the task a value the captured log
  could not hide. A secret not bound to the connection is none on both sides and only logged.
  **Window, accepted:** the worker decrypts when the attempt starts, before the task fetches; a
  secret added, bound or rotated in between (or the secret of a declared connection created
  after the check, or, on a worker without the key, a secret bound mid-attempt) is hidden by the
  harness but may appear in the worker-captured log. The worker's decryption is not audited: no value leaves
  the worker, and only the task's own fetch hands one out.
- **Not retried.** `ConnectionNotDeclared`, `ConnectionRefused`, `UsageError`,
  `FileShapeError`, `SourceRefused` and `CapExceeded` (`lakana.ingest._errors`) carry
  `retryable = False`, which `_retryable` honours for `IngestError`s of the `function` phase
  only (a user exception's own `retryable` attribute is ignored); `ConnectionChanged` is `True`.
- **The files helper's stores and HTTPS client** (`lakana.ingest._stores`, `_http`) take every
  value from the connection, nothing from the task's environment: the obstore stores get the
  endpoint, credential and `client_options` explicitly (`virtual_hosted_style_request=False`),
  the task's proxy as `proxy_url` and the trust bundle as `root_certificate`. obstore's
  constructors read every `AWS_*`, `GOOGLE_*` and `AZURE_*` variable (measured: an environment
  `GOOGLE_BEARER_TOKEN` or `AZURE_STORAGE_TOKEN` replaced the connection's key, and
  `AWS_SESSION_TOKEN` joined every S3 request), and a GCS credential provider can only hand a
  bearer token. So `_stores._without_cloud_environment` builds each store with those variables
  and `IDENTITY_ENDPOINT`, `IDENTITY_HEADER`, `MSI_ENDPOINT`, `IMDS_ENDPOINT` and
  `SERVICE_ACCOUNT` out of `os.environ` (under a lock, restored in a `finally` that also
  covers an interrupt) and puts them back after; a test per kind sets them and asserts the
  request carries only the connection's credential. With the connection's explicit key no IMDS
  or metadata fallback runs. **Residual, accepted:** only what `os.environ` shows is removed (a
  variable set with `os.putenv` or by a native extension reaches obstore), another Python or
  native thread reading these variables during a build sees them missing (glibc's `setenv` and
  `getenv` are not safe against each other), and a value another thread writes then is
  replaced by the earlier one. Only the task's own code can do any of this, and it is trusted
  (one instance, one trust domain). obstore's refusal of a value (a bad RSA key, a non-base64
  account key) is a `ConnectionSetupError` (a `UsageError`) that names the connection and never
  echoes the value; a bundle with no certificate that parses is refused before obstore sees it,
  naming
  `LAKANA_RUN__CA_BUNDLE`. The error class comes from obstore's structure only: its exception
  type, or its dump of the cause with every string literal (key, reply body) blanked first
  (`files._structure`). obstore's client
  falls back to `HTTPS_PROXY` without a proxy, so a task without the egress proxy gets an unused
  proxy (`127.0.0.1:9`) with the store's own host in `proxy_excludes`: the store connects
  directly and any other host fails closed. The httpx client has `trust_env=False` (no
  `HTTPS_PROXY`, `SSL_CERT_FILE`, `.netrc`), `follow_redirects=False` (a redirect is
  `SourceRefused`), and the path is percent-encoded per segment below `base_url`. A GCS key is
  passed on with `private_key`, `private_key_id` and `client_email` only (`gcs_base_url` and
  `disable_oauth` would redirect or unsign requests). Derived values are registered as secrets
  (Basic's base64 `user:password`, a SAS token without its `?`). Messages from obstore and
  httpx are scrubbed before they reach an exception (`files._scrubbed`): every registered secret
  form becomes `***`, URLs lose user, password and query, S3's `StringToSign`,
  `CanonicalRequest` and `SignatureProvided`, Azure's `AuthenticationErrorDetail`, signature
  query parameters and an `Authorization` header are cut; control characters in keys and URLs
  are escaped (`safe_name`). A certificate refusal is decided by type, never by the word: for
  obstore, rustls's `error: InvalidCertificate(` in its dump of the cause; for httpx, an
  `ssl.SSLCertVerificationError` in the exception chain. A 401/403 from obstore's text is the
  dump's `inner: Status { status: 401|403`, never the summary line or a body.
- **The REST helper** (`lakana.ingest.rest`, over `_http.send`) uses the same client, so the
  credential stays on the base URL's origin (`ConnectionAuth` and `OwnOrigin`). `path` is
  relative only (an absolute URL, `//host`, `?`, `#`, a backslash, a control character, an
  empty, `.` or `..` segment, also percent-encoded, or a stray `%` is a `UsageError` before anything is sent) and
  encoded per segment below the base path. A next link is resolved against the page's URL and
  must pass `same_origin` with the base URL (no userinfo), else `SourceRefused` before it is
  requested; a cursor, link or records hash an earlier page gave stops the read (`UsageError`),
  and `max_pages`, `max_bytes` (counted as bytes arrive, chunked bodies included) and `max_rows`
  bound it. Every `http` client asks for `Accept-Encoding: gzip, deflate`, and `_http.read_capped`
  (the REST pages, `files.read` over `http`, the OAuth2 token answer) counts the raw bytes against
  the cap and decodes them itself with `zlib.decompressobj().decompress(data, 64 KiB)`, counting
  each step against the cap too. After the end of a stream a gzip body starts a fresh decoder (a
  further member), and anything else is `SourceRefused` (not retried, as a body not of its
  encoding is): zlib would otherwise pile the bytes into `unused_data` uncounted and copy them
  quadratically (Batch A review I-1: a 27-byte member and a 32 MiB trailer passed a 1 MiB cap). A
  body that ends inside its stream is an `httpx.DecodingError` (retried), never a short body read
  as whole; `deflate` falls back to raw deflate at its first bytes, as httpx did. Any other
  `Content-Encoding` (zstd, br, a chain) is `SourceRefused` unread. httpx decoded a whole
  network chunk before the cap saw it: a 32 KiB zstd body became 1 GiB at a 1 MiB cap (M6 review
  M1, #356). Retries are classified by type and status only (408/429/500/502/503/504, httpx's
  timeout, network, remote-protocol and decoding errors, the egress proxy's 502/503/504; never a
  certificate refusal), within `retries` attempts and `retry_budget_seconds`, honouring
  `Retry-After`; a non-2xx body is never read. An OAuth2 401 calls
  `ClientCredentials.invalidate()` and sends once more with a new token; a second 401 is
  `SourceRefused` naming `lakana connection test`. A page is decoded as strict UTF-8 first (a BOM dropped; a NUL byte or invalid UTF-8 is a `FileShapeError`), so `json.loads` never guesses UTF-16/32 past the byte-level nesting check; polars reads UTF-8 only, and the OAuth2 token answer is decoded the same way. A CSV, JSON or NDJSON file is checked by `_formats.check_text` before any parser: data that starts with a compression magic number (gzip `1f 8b`, zlib `78` with `01`/`5e`/`9c`/`da`, zstd `28 b5 2f fd`, bzip2 `BZh`, xz `fd 37 7a 58 5a 00`) is a `FileShapeError` (polars inflates gzip, zlib and zstd by their magic, past the byte caps and the nesting check, which count compressed bytes: a 437-byte gzip `.json` crashed the task, M6 review I-1), and so is anything that is not strict UTF-8. A page or a JSON/NDJSON file nested more than `_formats.MAX_NESTING` (100) arrays and objects deep is a `FileShapeError` before it is parsed (`nested_deeper`, strings dropped, a running sum in pyarrow): pyarrow and polars recurse on the C stack and segfault the task at about 10,000 levels. A number no column holds (more than 20 digits, a float overflow, `NaN`/`Infinity`) becomes a stand-in through `json.loads`' hooks and a `FileShapeError` naming the field, never a retried "not JSON" or an `inf`. Field names and hosts in messages are cut to 100 characters. Messages show URLs through `shown_url`
  (escaped first, then userinfo, fragment and query values dropped). Each OAuth2 token, also a
  refreshed one, is registered as a secret when it arrives.
- **The SQL helper** (`lakana.ingest.sql`) only reads. Values reach a query only as bound
  parameters of `:name` placeholders (`_params.translate`, a tokenizer that skips literals,
  comments and `::`), never formatted into the asset's SQL. Every read is read-only at the
  source: PostgreSQL with `default_transaction_read_only=on`, SQLite on a `file:` URI with
  `mode=ro` (`ATTACH` and `DETACH` refused: SQLite would create the named file; the file is
  opened by the walker with `O_NOFOLLOW` per component and held open while SQLite opens it by
  path; the regular files the process opened meanwhile, read from `/dev/fd` and compared by
  device and inode, must include that file and nothing else that is still open (another
  thread's passing read is closed again by then, SQLite's file is not). A mismatch is walked and
  opened again, three times at most, then `SourceError`. The window from the walk to the second `/dev/fd` listing is held by one lock per process (`sql._OPEN_WINDOW`), never the query, and a retry waits 50 ms, then 100 ms, so another thread's burst of file activity (a scan of `/proc`) is not met three times, so reads of other files on other threads are not mistaken for a swap (PR #361 review): a swap for a link between the check and
  SQLite's open is refused (M6 review M8, #359). SQLite cannot be handed the walker's descriptor: given
  `file:/proc/self/fd/N` it reads the link and opens the name it holds, and a file unlinked and
  replaced by a link named `<name> (deleted)` was read, measured with SQLite through
  adbc-driver-sqlite 1.13), MariaDB and MySQL
  with `SET SESSION TRANSACTION READ ONLY` and `START TRANSACTION READ ONLY`. MariaDB commits
  before DDL, outside that transaction, so it gets only a statement whose first keyword is
  `SELECT`, `WITH`, `VALUES` or `TABLE`, never `INTO OUTFILE`/`DUMPFILE`; its tokenizer follows the
  session's `sql_mode` (an unknown mode, or a mode and server status that disagree about
  backslashes, sends nothing) and its values are plain scalars. Under the Docker runner libpq
  dials the relay (`hostaddr`) while `host` stays the connection's, so `verify-full` checks the
  real name; PyMySQL gets a socket to the relay and a TLS context for the real host. A query
  error is classified by SQLSTATE (MariaDB by error number). **Known limit, accepted (#357):** a
  refused PostgreSQL login is recognised by libpq's English words only, because libpq keeps no
  SQLSTATE for it (ADBC's error has none at connect, measured with 1.13); a server with a
  non-English `lc_messages` makes it a retried `SourceError` (the connection test: `failed`)
  whose message ends with `_check.PG_LOGIN_HINT`, never `credentials`. A login of Lakana's own to
  read the code was rejected as too much protocol code for the gain. libpq never
  reads the files of the user it runs as (`_check.conninfo`, also for the connection test): a
  connection carries no client certificate, so `sslcertmode=disable` never presents the worker
  user's `~/.postgresql/postgresql.crt` and key to a declared host, and `sslrootcert` (unless
  `verify-full` names the trust bundle), `sslcrl` and `passfile` point at `/dev/null/nowhere`, a
  path that cannot exist, so `require` never becomes a chain check against
  `~/.postgresql/root.crt` and `~/.pgpass` is never consulted. A service file
  (`~/.pg_service.conf`, `$PGSYSCONFDIR/pg_service.conf`) is read by libpq when `PGSERVICE` is
  set, and the bundled libpq has no `servicefile` keyword (measured: "invalid connection
  option"), so `sql.read` connects inside `_stores.without_variables` with `PGSERVICE`,
  `PGSERVICEFILE` and `PGSYSCONFDIR` out of `os.environ` (the lock and residuals of the cloud
  variables apply); the local runner's task environment never holds them anyway, and the
  connection test's subprocess gets only `LAKANA_CA_BUNDLE`. This mattered under the local
  runner, where the worker is a developer's or an operator's own account (M6 review M9, #360;
  Batch A review M-3).
  **Residuals, accepted:** PyMySQL interpolates values client-side with its own escaping (no
  server-side prepared statement), so the wire text holds them, though the asset's SQL never
  does; and read-only is a property of the transaction, so a source user with write rights could
  still call a function with side effects inside a `SELECT`. The docs tell teams to give a
  connection a read-only database user.
- **A `tcp` connection's TLS is the team's driver's.** The relay forwards bytes it never reads; a
  client checks the certificate for the real host only if it takes that name apart from the
  address it dials (the SQL Server recipe passes `sock=` to the relay and the real host as
  `dsn`). **Residual, accepted:** with python-tds 1.17.1 and pyOpenSSL 26.2 or later the name is
  checked against the certificate's CN only (a mismatch fails closed before any login; a name in
  the SAN alone cannot work); `docs/site/how-to/read-from-a-sql-server-database.md` says so and
  recommends a read-only login.
- **Residual, accepted.** Deployed code sees the credentials of the connections its asset
  declares. Under the docker runner it can send them to the endpoints of those connections only
  (task egress); under the local runner, to any host the worker reaches. Reviewing an asset's
  `connections` is reviewing what it may read and where it may send. The fetched values live in
  the task process's memory, which the task's own code can read anyway.
- **`lakana load` writes bronze only, checked before the body** (`POST
  /api/v1/environments/{env}/namespaces/{path}/tables/{name}/load`,
  `CatalogService.check_can_load`). In this
  order: the target's first namespace segment is `bronze` (`catalog.loads.require_bronze`, a 422
  with the same text for the CLI, the SDK and a raw request), the caller's write right
  (`check_can_append`, or `check_can_replace` with `CREATE_TABLE` for a first load), the
  environment's write guard (a protected environment needs break glass with
  `MANAGE_ENVIRONMENT`, also for a dry run, so nothing is uploaded before the 403), then the
  namespace and the snapshot pin; rights before existence, as every catalog precheck. The body
  then takes the governed Arrow path of `table append` (byte cap, type allowlist, full
  validation), and the write is audited by the core write it calls (`TABLE_APPENDED` or
  `TABLE_WRITE`; there is no `via: load` detail). The CLI bounds what it reads before it uploads:
  the file's size, then Parquet and Arrow batches counted as they decode (dictionaries decoded
  first), compressed Arrow IPC refused. The generic append and
  replace routes, which assets use, keep accepting any layer.

### The record of files read (#344)

A run of a deployed asset that reads files incrementally sends, on its append, replace or merge,
the list of files `files.read` handed it: the Arrow schema metadata `lakana.files-read` (the
spelling of earlier releases, `lakana.files_read`, is read too)
(`lakana_core.catalog.files_read`). The server takes it off the upload and checks it before
anything else reads it (`_taking_record` in `api/platform/tables.py` calls `split_files_read`
and `parse_files_read` first, then the catalog write), so every bad record is a 422 that names
the cause and the next step, never a 500, and nothing is written.

- **Only a task's bound token may send one** (`task_scope.bound`). A personal token, a service
  account's token or an unbound task token is refused with "Only a run of a deployed asset may
  send a record of the files it read …; remove it from the upload." Pinned by
  `test_only_a_bound_task_may_send_a_record` and, over HTTP,
  `test_a_user_upload_with_a_record_is_refused_naming_the_cause`.
- **Only connections the asset declares** (`bound.connections`, from the deployed manifest);
  any other is refused naming `@asset(connections=[...])`. Pinned by
  `test_a_connection_the_asset_does_not_declare_is_refused` and
  `test_a_bad_record_is_a_422_naming_the_cause_and_writes_nothing`.
- **Only its own table.** The record rides on a write, and a bound token may write only its
  asset's table (`GrantAuthorization._check_task_scope`). A task can therefore only make its own
  table skip or re-read files, which its write right already lets it do: no new power.
- **Bounded before it is parsed:** at most `MAX_RECORD_BYTES` (64 MiB, a quarter of the upload's
  body cap), at most `MAX_FILES_READ` (100,000) files plus the header, no line over
  `MAX_LINE_BYTES` (32 KiB), so each `json.loads` sees one small object. Every field is bounded
  after: a connection name of at most 63 characters, a path of at most 1,024, a size that fits a
  signed 64-bit integer, an ETag of at most 512; times within 30 days of years 1 and 9999 and
  names holding NUL or a lone surrogate are refused, so no value reaches the database it cannot
  store.
- **Written in the commit's transaction** (`record_files_read` from `append`, `_record_write` and
  `_publish_table`): a commit that loses its race records nothing
  (`test_files_read_are_written_in_the_commits_transaction`). A committed replace deletes the
  table's earlier record in the same transaction, sent or not, since none of the old files' rows
  remain. A set-back deletes the rows of the snapshots it takes out of `main`
  (`forget_files_read` over `own_chain` in `roll_back`'s `settle()`), so their files are read
  again.
- **Internal.** No route lists the record. Core strips all schema metadata before a write
  (`strip_field_metadata`), so the key never reaches a data file. The history and load routes
  refuse an upload that carries one with a 422 (`_refusing_record`), so it is never dropped
  silently; the SDK's `_send_arrow` drops a stray key from a caller's own table and sets it only
  for the harness's append, replace or merge.

**The worker's half.** Before an append or merge task with a time watermark starts, the worker
loads the target's record within 30 days of that watermark (`files_read_for_task`: at most the
newest `MAX_FILES_READ` rows; with that many it adds the oldest loaded time as a `horizon`, at
or before which `files.read` takes every file as read whatever `since` is, so a busy table never
stops its asset; the same past `RECORD_BUDGET_BYTES` less `MAX_LINE_BYTES` of entries. A run
that read more reports only its newest files under both bounds (the count bound less
`CONNECTION_RESERVE`), plus the newest file of each connection left out, so the 64 MiB server
cap never refuses it and no connection is taken as new. `record_files_read` skips a file the table already recorded, looking up exact keys
1,000 at a time; the record also names every connection with a row in the window) and
writes it, unescaped UTF-8, as
`files-read.json` into the task's private work directory (`write_files_read` in
`lakana_worker/runners.py`): the attempt directory under the local runner, `<attempt>/task`
(`/work` in the container) under Docker. A stale file is removed first and the new one is
created `O_CREAT | O_EXCL | O_NOFOLLOW`, mode 0600, so nothing planted at the name is written
through. The description names it in `files_read_path`; no record is sent for a replace or
history asset, a table without rows (no watermark: `files.read` then reads every file) or a
watermark that is no time. The harness reads from an absolute path at most the bytes
`MAX_FILES_READ` entries of the longest legal fields can take, every character escaped
(`_RECORD_MAX_BYTES`, with its own message), and refuses anything but `{"files": [...],
"horizon"?: ...}` of at most `MAX_FILES_READ` well-formed entries, naming the field and never a
value. The harness sends what was read only for an append or merge whose watermark column is a
timestamp, the time the server prunes by, so no record grows unpruned; it passes it to the
client through a context variable (`_sending_files_read`), not a public parameter. The record is the task's own table's metadata, which its token can
already read; it carries file names and sizes, never contents or credentials. A task that edits
the file can only make its own `files.read` skip or re-read files, which its write right
already allows.

## Audit log (M3e — shipped)

- **The audit log is real.** `lakana_core.audit`: `AuditEvent` is the append-only row model,
  `AuditService.record` writes one per event, and `AuditService.query` gates reads behind a
  new instance-scoped `Action.READ_AUDIT_LOG` — the log is itself sensitive (a `WHERE`
  clause can contain a customer's name), so it sits behind its own privilege rather than
  being globally readable, exactly as planned.
- **A stored event type this release does not know reads as `AuditEventType.UNKNOWN` (#613).**
  A newer release can write one before a downgrade. `event_type` is a VARCHAR(64) without a check
  constraint on SQLite and Postgres (never a native enum), read through
  `lakana_core.models.audit_event.StoredEventType`, which maps an unknown text to `UNKNOWN` instead
  of failing the page with a `LookupError`; `AuditService.query` reads the stored text alongside
  (`event_type_raw` in the answer), so a downgrade hides no row and no type. `UNKNOWN` is never
  written (`AuditService.record` and the column type refuse it) and never a filter: the route's parameter is
  `AuditEventFilter` (every type but `UNKNOWN`, so OpenAPI never offers it; 422), and
  `AuditService.query` refuses it too. It has no
  `CONTENT_FIELDS` entry, so of another principal's unknown event a reader without
  `READ_QUERY_TEXT` sees only the fields in `SHOWN_FIELDS` (a field name means the same in every
  event) and every other field withheld. Pins: `test_an_event_type_this_release_does_not_know_*`
  (core and route).
- **Content in other people's audit events (query text and column values) needs `READ_QUERY_TEXT`,
  which no role carries (#88, #239).**
  `ROLE_ACTIONS[ADMIN]` is `frozenset(Action) - {READ_QUERY_TEXT}`; the right is granted as a single
  action, on the instance only (`GrantService.grant` refuses another kind with the command to use; the
  log it applies to is instance-wide, and an environment-scoped right would have to be checked per
  row against `securable_environment`, which events without one cannot answer). It is not a
  task-token action. `AuditService.query` is the **one read path** of the log and does the hiding,
  in core: every row it returns is a `ShownAuditEvent` copy (deep-copied `detail`, never the ORM row,
  so nothing a caller does is flushed back), and for a row whose `principal_id` is not the reader's
  (a `NULL` principal included) each field of `lakana_core.audit.content.hidden_fields` is replaced
  as its `Hiding` says, unless `permits(p, READ_QUERY_TEXT, instance)`, asked once per page and only
  when a row has something to hide. `Hiding.FINGERPRINT` (query text only) gives `fingerprint`
  (`{"sha256": hex of UTF-8, "length": characters}`; a non-string value by the fingerprint of its
  sorted JSON; `None` and a stored fingerprint, 64 hex digits and an int, pass unchanged).
  `Hiding.WITHHELD` gives `WITHHELD` (`{"hidden": true}`): no value, no digest, no length, whatever
  was stored (only `None` stays `None`). It is for a value from a small set, which an unsalted digest
  plus a length would give back: a watermark (#239) is the highest value of an incremental key,
  which is an int, long, decimal, date or timestamp (`catalog/watermark.py`), stored typed
  (`date:2026-10-20`, `long:7340219`); the re-review recovered such values from their digests in
  seconds by trying candidates. The reader's own events are always full. **Classification:**
  `CONTENT_FIELDS` (per event type, each field with its `Hiding`: `QUERY_COMPLETED.sql_text`
  fingerprinted, `TABLE_WRITE.watermark` withheld, a value of the table's key column that a
  reader of the log need not hold `READ_TABLE` for, #239, and `SOURCE_VIEWED.view_sql_sha256`
  withheld, the digest of a view's SQL that a short text could be confirmed against, #587) and `SHOWN_FIELDS` (field names that are
  never content in any event: names, ids, counts, times, fixed reasons) are the one list. A field in
  neither is withheld (fail closed: a new field never leaks, not even as a digest), and
  `AuditService.record` warns `UnclassifiedAuditFieldWarning`, which `pyproject.toml` makes an error
  for the whole test suite, so any test that reaches a `record` call turns an unclassified field
  into a failing test. Decided as shown: a break-glass `reason` (written for the reviewer of the log),
  `problem` of `CODE_INTEGRITY_FAILED` (fixed sentences), table and column names, and `schema_diff`
  (column names and types, no defaults or values). No other event carries a column value: a
  check's `CHECK_FAILED` has the count of failing rows, never the rows; `TABLE_ROLLED_BACK`,
  `TABLE_KEPT` and maintenance reports hold snapshot ids and check names; row filters and column
  masks are audited by id and subject, not their expression. Descriptions are never in an event
  (only their lengths). The fingerprint is unsalted on purpose (the same query is recognisable
  across events): a reader who guesses the exact text can confirm it; short or templated queries are
  guessable. Residual: a legacy field written by an older release and no longer in either list is
  hidden from readers without the right (over-hidden, never leaked). No other route returns another
  principal's SQL: the query status is submitter-only, the query list never selects the text, and
  the worker's and server's other audit reads (`TABLE_ROLLED_BACK` lookups, the download dedup) are
  internal and return nothing to a caller.
- **What is stored: `LAKANA_AUDIT__QUERY_TEXT=full|hash|off` (default `full`).**
  `lakana_core.audit.content.stored_query_text`, used by `runs.store.query_completed_detail` (the
  one builder of `QUERY_COMPLETED`, for the worker, the sweep and a cancel), stores the text, its
  fingerprint or `None`. The mode is process-wide, installed once at start by the server's lifespan
  and the worker's `main` (`install_query_text`, validated by `AuditConfig`; an unknown value stops
  the start, naming the setting), so both must be set alike. Existing rows are never rewritten; the
  `query_runs.sql_text` column keeps the text for the submitter's status read either way.
- **Reads of the audit log are audited (#88).** `AuditService.query` writes `ACTIVITY_VIEWED`
  (`view: audit_log`, instance scope) through `record_view` before it builds the answer, with
  `filters` (`event_type`, `environment`, `token_key_id`, `since`, `until`, `limit`), the counts of the page actually
  shown (it reads `limit + 1` rows to know the next cursor and counts `limit`), and the targeting key
  `{"principal_id": id}` for a filter on someone else, by id, name or token. Same dedup, exemptions (a filter on the
  reader's own id; a page of only the reader's rows), fail-closed 503 and no `ADMIN` exemption as the
  other views. A `PermissionDenied` comes before anything is read or recorded.
- **A sort of the audit log reveals nothing a reader does not see (#856).** `sort` takes
  `occurred`, `event`, `who` and `on` (`AUDIT_SORTS`): the time, the type, the principal's name and
  the securable, which `_shown` never hides; only `detail`'s content is hidden, and nothing sorts by
  it. A sorted page goes through the same filters, the same `_record_read` and the same `_shown` as
  the default order, so every order shows the same events and records the read the same way; its
  cursor (`AuditCursor.values`, keyed by `audit_cursor_types`) is refused in any other sort. A change
  that hides one of those four fields from some reader must drop its sort. Pins:
  `test_query_sorts_by_event_who_and_on_one_a_page`,
  `test_list_audit_events_sorted_by_another_field_pages_by_its_own_cursor`.
- **Catalog changes without an event before M7 part 3b now have one.** Each is written in the
  transaction of its change, with the actor and the object as securable: `NAMESPACE_CREATED`
  (`namespace`, dotted) and `NAMESPACE_DROPPED` (`namespace`, `revoked_grants`), for the platform
  API and the Iceberg REST catalog alike; `TABLE_CREATED` for an external table (`table_id`,
  `kind: EXTERNAL`, `location`, the pattern relative to the environment's storage root, and
  `format`); `ARTIFACT_UPLOAD_ABORTED` (`artifact`, `upload_id`). A rebuild
  (`lakana_core.catalog.rebuild`) writes `TABLE_DROPPED` (`reason: rebuild`, `rebuild_reason`) and
  `TABLE_REBUILT` (`table_id`, `reason`, `run_id`) next to its run's `RUN_STARTED`. No detail names
  a repository or a deployed file's path: the audit log is read with `READ_AUDIT_LOG` alone, and
  a file is named only to a caller with `READ_TABLE` (the rebuild's answer has `path: null`
  otherwise). A refused change rolls back and writes no event. The new fields (`namespace`,
  `revoked_grants`, `format`, `upload_id`, `rebuild_reason`) are in `SHOWN_FIELDS`.
- **Reads of a deployed file are audited (M7 part 3a).** `table_definition_file`
  (`lakana_core.projects.definition`) writes `SOURCE_VIEWED` (the table as scope; `repository`,
  `path`, `commit`) through `record_source_view` before it returns a file's text, once per reader,
  table, commit and path within `LAKANA_AUDIT__VIEW_WINDOW_MINUTES`. `record_view` and
  `record_source_view` share `_record_once` (lookup, write, fail closed). `LAKANA_AUDIT__VIEWS_ENABLED`
  never turns it off. A location answer, `restricted`, `not_recorded` and `too_large` write nothing
  beyond the usual `AUTHORIZATION_DENIED` of the first `READ_TABLE` check; the gate's own checks use
  `permits`. If the row cannot be written, `AuditUnavailableError` and no text.
- **Denial rows are bounded per principal.** `DenialAuditLimiter`
  (`lakana_core.audit.denial_limiter`) allows `LAKANA_AUDIT__DENIALS_PER_PRINCIPAL_PER_MINUTE`
  (30) rows per principal per minute, a token bucket modelled on the server's `AuthAuditLimiter`;
 one limiter per process is passed to every `AuditingAuthorization` (required argument:
  a server's `app.state.denial_audit_limiter`, a worker's `main`), because one per request would
  never limit. A refused denial is still a `PermissionDenied`; it is not recorded in the table, and the
  next row recorded for that principal carries the number not recorded as `detail.suppressed` (an
  operator reads it with `lakana audit list --event-type AUTHORIZATION_DENIED`). **Each denial that
  is not recorded is logged**: one INFO line from `AuditingAuthorization.authorize`, in the server's
  and the worker's log (`lakana_core.audit.authorization`), `AUTHORIZATION_DENIED not recorded in
  the audit table, because principal <id> is over LAKANA_AUDIT__DENIALS_PER_PRINCIPAL_PER_MINUTE:
  action=<ACTION> object=<KIND env.namespace.table>`. The names are escaped and cut at 200
  characters (`shown`); no SQL and no token is in it. The line is one per suppressed denial, so the
  log, unlike the table, grows with a flood; an operator filters it on the logger name. Above INFO
  (`LAKANA_LOG__LEVEL=WARNING` or `ERROR`) the line is not printed: the denials over the rate
  then leave only the summary row in the table, and the documentation of the setting says so. The
  line's level is not raised for that. When the
  server stops cleanly (lifespan exit) or the worker stops, the counts still pending are written as
  one summary row per principal (`flush_suppressed`, `detail.suppressed`, no object), for at most 100
  principals and about 3 s, so that a slow database cannot outlast the container's stop timeout; one WARNING
  says how many principals' counts were left out. Three properties hold: the
  **first denial of each (principal, action) is always recorded**, so a principal that used up its
  rate on one action still leaves a row for every other one; each principal has its own bucket, so
  nothing one principal does uses up another's rows; and the tables are bounded
  (10,000 principals, 50,000 principal-action pairs), evicting the oldest, which can only record more.
  Residuals: once a principal is over its rate, **which object it probed is in the process log, not
  in the audit table** (the first denial of each action is the exception): a principal can pad with
  many harmless denials and then make the real probe, which leaves no row, only a log line; the
  padding itself is visible as a burst of 30 rows and a `suppressed` count. The pending count of a
  process that is killed rather than stopped (a crash, `SIGKILL`, the memory watchdog's exit) is
  never written; the limiter is per process, so N processes record up to N times the rate; a
  restart forgets it. A flood by
  an attacker holding thousands of principals can evict another principal's `suppressed` count,
  not its rows.
- **Every existing `authorize()` call site is audited without having been individually
  touched.** `AuditingAuthorization` wraps whatever `AuthorizationService` a caller already
  holds and records `AUTHORIZATION_DENIED` for the `PermissionDenied` it lets through, up to a
  rate per principal (below); authentication success/failure is recorded at the other seam,
  `get_principal`.
  `GrantService`, `SecretService`, `CatalogService`, `PatService`, `TaskTokenService`,
  `GroupService`, and `PrincipalService` additionally call `AuditService.record` explicitly
  at their own mutation points — grants, secrets, environment lifecycle/storage/protection
  changes, group creation/deletion/membership, PAT issue/revoke, task-token mint/revoke, and
  principal creation/deactivation all record an event, and repeating a revoke or
  deactivation is a no-op rather than a second event for grants, secrets, PATs, task tokens,
  row filters, and column masks alike — and the worker's `run_one` records `QUERY_COMPLETED`
  after a query finishes executing.
- **`GroupService.delete_group` refuses while it still has active references (M3f security
  re-run).** Hard-deleting a group used to let `ON DELETE CASCADE` FKs on
  `grants.group_id`/`row_filters.group_id`/`column_masks.group_id` remove every grant, row
  filter, and column mask that targeted it, with no audit event and only `MANAGE_GROUP`
  required — a member who also held a direct grant would then read a table unfiltered and
  unmasked. `delete_group` now raises `ConflictError`, naming only the counts, while any
  active grant, row filter, or column mask still references the group; a revoked reference
  does not block it. Once permitted, it records `GROUP_MEMBER_REMOVED` for each cascaded
  membership and a new `GROUP_DELETED` event, and `create_group` records `GROUP_CREATED` —
  all new `AuditEventType` members, added to the existing `String(64)`/non-native-enum
  column with no migration needed (see `0011_m3f_security.py`'s own widening).
- **Same-transaction atomicity is not uniform across every event type.** Grant changes,
  secret operations, environment lifecycle/storage/protection changes, and query
  completions are written in the same transaction as the action they record, riding along
  with that action's own commit. Authentication events and authorization denials commit
  their own row immediately instead (`AuditService.record(..., commit=True)`), because the
  action they would otherwise ride alongside never happened — there is nothing else about to
  commit in the same transaction.
- **Each event names the personal access token that acted (M8b).** `audit_events.token_key_id` is the
  public key id of the token (`PrincipalRef.token_key_id`, set only by `PatService.verify`), never
  the secret; it is for telling an agent from its person and decides no permission: no code may read
  it to allow or refuse anything. `get_principal` calls `attribute_events(session, principal_id,
  key_id)` after the token is verified, and `AuditService.record` then tags the events of that same
  principal in that session, so a new event needs no code. An event about work somebody else may
  finish (a run, a query, a deploy; the sweeps; a waiting job start) takes the key id stored in the
  work's row instead: pass `token_key_id=` explicitly, or call `attribute_events` with the row's
  values as `pipeline.py` and `deploy.py` do. The tasks of a run take `Run.task_token_key_id`, which is
  `None` when the run writes as somebody else than whoever started it. `None` for a browser session, a CI token, a task token
  and a scheduled run; `TASK_TOKEN_MINTED` names the token behind the task's. Tests:
  `test_audit_service.py`, `test_audit_tokens.py`.
- **Each event names its principal, and the log filters by a name (#827).** `ShownAuditEvent`
  carries `principal_name`, read for the page's principal ids in one query (`None` for an event
  attributed to nobody); `?principal_name=NAME` is the `principal_id` filter of that principal, so its
  `ACTIVITY_VIEWED` targeting key is the same `{"principal_id": id}` (none for the reader's own
  name), a name nobody has matches no event and records nothing, and both filters at once are a
  422. A name tells a reader of the log nothing new: the details already name principals
  (`actor`, `principal`, `submitted_by` are in `SHOWN_FIELDS`). Settings › Audit log
  (`ui/src/settings/AuditPage.tsx`, administrators only) shows the page as the server sends it:
  a fingerprint as "Hidden: SHA-256 …, N characters", a withheld value as "Hidden", every server
  string through `VisibleText`; it keeps nothing and polls nothing.
- The read path is `GET /api/v1/audit-events`, gated by `Action.READ_AUDIT_LOG`. It returns
  `{items, next_cursor}`, newest first, at most `limit` (1–1,000, default 100) per page. The
  cursor is an opaque keyset position on `(occurred_at, id)`: it grants nothing, since every
  page re-runs authorization and the caller's filters, and a malformed one is a 422.
- **A list's cursor is sealed to its question, not secret (M12).** Every list takes `limit` and
  `cursor` through one dependency (`api/platform/listing.py`, `get_paging`), which puts a digest of
  the route, the path, the filters, the caller's id and, for a list of texts, the reader's languages
  before the cursor and refuses another one with `cursor_mismatch`. The position behind it is
  readable base64, so it holds nothing the answer withholds: the runs of an A/B test name their row
  by a digest, never by its id or the task run's (pin:
  `test_the_cursor_of_the_runs_names_no_row_and_no_task_run`). When that row is gone, the answer is
  one `cursor_invalid`, the same for a deleted row and for one the reader may no longer see (pin:
  `test_the_runs_go_on_exactly_after_the_last_row_or_say_to_start_again`). The digest is no key and grants nothing: anyone may forge it, so every
  page authorizes, filters by read before the page is cut, and range-checks the position again
  (pins: `test_every_list_answers_a_page_and_refuses_a_foreign_cursor`,
  `test_a_cursor_of_another_person_or_environment_is_refused`). A page cut by a right gives a cursor
  only when a readable row follows, so neither its length nor its cursor tells of a hidden row.
- `GET /api/v1/whoami` requires authentication but performs **no authorization check**:
  it only describes the caller back to itself (name, type, task-token scope, and its own
  access flags `admin`, `has_access` and `may_deploy`, each about the caller only and asked with
  `permits`; `admin` and `may_deploy` follow the credential's scope, so a task or CI token is
  never `admin` (`GrantService.is_admin`: `grants.admin.credential_acts_as_admin`, i.e. `permits(MANAGE_GRANT)` and `holds_instance_admin`
  on the instance, #542)), which reveals nothing a 200-versus-401 probe of any other route doesn't. `lakana login` uses it
  to confirm a credential before saving it.
- `GET /api/v1/info` likewise requires authentication, performs no authorization check and
  returns only the platform version (`importlib.metadata`, never a string in the code) and the
  operator's three artifact limits (`artifact_limits`: `max_files`, `max_file_bytes`, `max_bytes`;
  numbers that an upload's refusal names anyway, sent so the CLI can scan a tree against them
  before it sends a byte). The version is deliberately not on `/healthz`. `lakana --version` asks it once (no retry) under one 3 s deadline for the whole lookup and never fails
  because of the answer.
- The refusal of a client newer than the server (400 `client_newer_than_server`, #975), and of one
  too old for it (400 `client_older_than_server`, #968), names the
  server's version too, so it keeps the same rule: `refuse_unfit_client`
  (`lakana_server/client_version.py`) runs inside `get_principal`, after the credential is verified,
  never in a middleware before it. A request with no credential or a wrong one gets the 401 first and
  learns nothing of the version; a route that takes no credential (`/healthz`, the CI token exchange,
  the sign-in links) never checks the client. `test_a_caller_without_a_valid_token_learns_no_version`
  pins it. A header value is echoed only after it matched the release pattern (digits and dots, an
  `a`/`b`/`rc` or `.post` suffix), so it cannot carry text into the message.

**All five M3 sub-projects have shipped** — M3a (identity and
credentials), M3b (authorization and grants), M3c (row filters and column masks), M3d
(secrets), and M3e (the audit log, above). **M3 itself is not closed**: the security-review
exit criterion is being re-run after the M3f fixes above — see
`docs/security/threat-model.md`, "M3 exit criteria".

## Authorization: `authorize()` vs `permits()`

- **Use `authorize()` for actions, `permits()` for visibility.** `authorize(principal, action, scope)` raises `PermissionDenied` when a principal lacks the grant; it is the control for mutating operations — creating, updating, or deleting anything. `permits(principal, action, scope)` returns a boolean and is for visibility filtering — deciding what to return from a list. `permits()` does not audit, so never use it to gate an action.
- **Explaining access goes through the decision itself (#147).** `GrantAuthorization.explain`
  returns a `Decision` (allowed, the covering grants, the refusal's text); `authorize` raises from
  it and `permits` is built on `authorize`, so there is one decision. `GET
  /api/v1/principals/{name}/permissions` (`GrantService.explain`,
  `lakana_core.grants.explain.explain_permissions`) asks it action by action and adds only what
  the call sites add beyond the authorizer: for `MANAGE_GRANT`, `MANAGE_GROUP` and `MANAGE_TOKEN`
  the `holds_instance_admin` check of `authorize_admin_only` (through `needs_admin_role`, so the
  module is no call site). A new rule that a call site adds beyond the authorizer must be added
  there too, or the explanation says "allowed" where the route refuses;
  `tests/test_access_explain.py` compares every answer with the routes' own checks over a matrix
  of direct, group and role grants at every level. Who may ask: a principal about itself with a
  personal token (a task token never: it goes through `authorize_admin_only` and is refused),
  anyone else only through `authorize_admin_only(MANAGE_GRANT)`, which runs before the principal
  is looked up, so an unknown name is the same audited `403`. An administrator gets `404` for an
  unknown principal or object; a principal asking about itself is answered for a missing object
  as for one no grant names, so the route is no oracle for what exists.
- **Many visibility questions at once: `permits_each` (#374).** `lakana_core.auth.permits_each(authz, principal, questions)` answers a list of `(action, securable)` pairs, each exactly as `permits` would. A service that implements `BatchAuthorization` (`GrantAuthorization`, and `AuditingAuthorization`, which delegates and records nothing) answers in one go; any other is asked question by question. `GrantAuthorization.permits_each` runs the same decision as `explain` (`_narrowed` for a task or CI scope, then `_decide` over the grants), from one read of the memberships and grants, one read of the environments' ids (`identity.environment_ids_in`, live environments only, as `resolve_environment_id`) and one read of each environment's tables (`identity.table_ids_in`, the same joins as `resolve_table_id`). `CatalogService.list_environments` and `list_deleted_environments` filter through it (#369), so their statements do not grow with the environments. `test_permits_each_agrees_with_permits` runs it over every case of `test_permits_agrees_with_authorize`; table, namespace, environment, task-token, CI-token and refused questions mixed in one batch are pinned too.
- **Any new `AuthorizationService` implementation must implement both.** This includes test doubles and mocks. `permits` is defined as "`authorize` would not raise" — if `authorize()` raises on a call, `permits()` must return False for the same inputs.

## Query reads and submitter scope

- **Query reads are scoped to the submitter.** `QueryService.get_query_run` returns 404 for a run submitted by another principal, indistinguishable from a run that does not exist. A run whose submitter was deleted (principal_id NULL) is readable by nobody. Admins audit query completions through `QUERY_COMPLETED` events, not by downloading result bytes from the API.
- **The status read returns the submitter's own SQL for `written` and `write` runs only.** `GET …/queries/{id}` carries `sql` (the text as submitted) when `QueryRun.origin` is `written` or `write`, and `null` for `preview`, `check`, `maintenance` and `task`: those texts are the server's own (a preview, check rows, `-- maintain …`) or a task's code, not the person's query. It adds no reader: the read stays submitter-only (and a task token's own-runs scope), and a manager who sees a run in the list still cannot read its SQL. The same body carries `origin`, the three times, `result_rows`, `result_bytes` and the `error_line`/`error_column` of an `invalid_query` failure, which reveal nothing the submitter did not already own. **The cancel answer is the same document for the submitter. Anybody else gets only the fields that the environment's query list has too** (`queries.SHOWN_TO_OTHERS`, taken from `QueryListOut`: id, status, mode, target, origin, error cause and the three times); every other field is `null`, `waiting_for` as well. A field added to the status is left out for others until the list shows it, and `test_every_field_of_a_status_is_decided_for_others` fails until somebody has decided. The values: `test_a_cancel_answers_others_with_what_the_query_list_shows`. Tests: `test_the_status_of_a_write_has_its_sql_and_a_server_made_run_has_none` (each origin) and `test_a_managers_cancel_of_anothers_run_does_not_return_its_sql`.
- **A whole-result download is the run's own and is audited as an export.** `GET …/queries/{id}/result` with `format=arrow`, `csv` or `xlsx` reads the run through `get_query_run` before anything else, so a caller who may not read it (another person, a manager, a task token of another token) gets the status read's 404 and no `QUERY_RESULT_EXPORTED`. The route decides every refusal first (409, the paging 422, the file slot's 503 or, for the caller's own, 429, `XlsxRefused`, and `ResultFileRefused` for a column whose type the CSV writer cannot write even after `file_cells` flattened every extension type to its storage; CSV and xlsx are written whole into a temporary file before the export is recorded, so a writer error or a value the writer fails on cannot land mid-body), then `QueryService.record_export` commits the event (securable: the environment; detail `query_id`, `format`, `rows`, `size_bytes`) before the first byte. A JSON page writes none, and neither does an Arrow download by a token bound to a task attempt, as for `ARTIFACT_DOWNLOADED`: a pipeline reads its inputs as Arrow on every run, and only that justifies the exemption, so the same token's CSV or xlsx download writes the event. CSV and xlsx read the stored file whole, so they take a file slot (`result_file_limiter`: 2 per process, 1 per principal, `result_file_limit`: 503, or 429 for the caller's own, `Retry-After: 1`) before the read and give it back once the file is written to its temporary file (`tempfile.TemporaryFile`, under `TMPDIR`), on every exit; the finished file is then sent from disk in 1 MiB pieces without a slot, so a client that stops reading holds none, and `ResultFileResponse` closes the temporary file when the body ends, fails or never starts. Each such file also counts, from before the read until that close (or a failed preparation), as one of the principal's open result files (`open_result_file_limiter`, `OPEN_RESULT_FILES_PER_PRINCIPAL = 2` per process, no total); a third is `result_file_limit` 429 `Retry-After: 1` ("You already have 2 result files being downloaded; finish or cancel one, then try again.") before any read or audit, so one person's paused downloads keep at most two results' worth of `TMPDIR`. The Arrow file streams from storage with `read_chunks` and takes none. Nothing is cut or rounded: xlsx refuses what one sheet cannot hold (`result_files.XlsxRefused`) and writes as text what a spreadsheet number would round. Tests: `test_a_download_of_another_principals_run_is_404_and_writes_no_export_event`, `test_a_bound_task_token_writes_an_export_event_for_a_file_but_not_for_arrow`, `test_an_xlsx_refusal_is_422_with_the_sentence_and_writes_no_export_event`, `test_the_file_slot_and_open_file_are_given_back_when_the_body_ends_or_preparing_fails`, `test_a_file_streams_without_a_slot_and_its_temporary_file_closes_when_the_client_goes`, `test_a_third_open_file_of_the_same_person_is_429_and_writes_no_export_event`, `test_another_persons_open_files_do_not_hold_up_yours`.
- **A result in parts is read only by the task attempt that asked for it, and goes when the attempt is over (#22).** `batch_rows` on `POST …/queries` (`QueryService.submit_query`) is taken only from a token bound to a task attempt (`p.task_scope.bound`), only for a read (with a `target` it is `BATCH_ROWS_READ_ONLY`, 422) and only from 1,000 to 1,000,000 rows; anyone else, a person's PAT and an unbound task token included, gets `BATCH_ROWS_TASK_ONLY` (422), for a read and a write alike (who may ask is decided first, `refuse_batch_rows`), and nothing is queued. The worker stores the parts as Arrow IPC files under `_artifacts/queries/<run id>/part-NNNNNN.arrow` (`execute_query_parts`: one part in memory at a time; totals bounded by `max_write_rows` and `LAKANA_QUERY_LIMITS__MAX_BATCHED_RESULT_BYTES`, default 64 GiB; a failed read deletes what it stored). `GET …/queries/{id}/result` for a run with `batch_rows` (from submission on, finished or not) answers only a token bound to a task attempt, on top of `get_query_run`'s own rule (which already requires the same token): the same person's PAT, an unbound token, another token and another principal all get the 404 of a run that does not exist. Such a read is a pipeline input, so a part is not recorded as `QUERY_RESULT_EXPORTED` and takes no file slot; the whole result, a JSON page, CSV and xlsx of a parts run are refused (`RESULT_IN_PARTS`, 409), `part` on a whole result is `NOT_IN_PARTS` (409), a part past the last is `PART_OUT_OF_RANGE` (404) and another format or paging with `part` is 422. The worker commits `result_location` (the parts' directory) while the run is `RUNNING`, before the first part, and sets `result_parts` only once every part is stored; a run that is no longer `RUNNING` at that moment stores nothing (`PARTS_RUN_ENDED_MESSAGE`). The route checks `batch_rows`, not `result_parts`, for the bound-token rule, so an unfinished or failed parts run is hidden from everyone else from submission on, and the task's own token gets the "has not succeeded" 409 for it. `sweep_task_result_parts` (worker housekeeping, every `LAKANA_RUN__SWEEP_INTERVAL`, up to 100 runs a pass, starting at a point of the id order that moves with each pass so runs whose storage keeps failing cannot hold the rest back) takes every run with `batch_rows` and `result_location` set that has ended (not `QUEUED` or `RUNNING`, so its worker has normally stopped writing there) and whose attempt is over (its task run not `RUNNING`, its token's `claim` not the task run's `claim_count`, or the task run or token gone). It lists the directory, deletes everything in it whatever `result_parts` says, then clears `result_location`; the route then answers `PARTS_REMOVED` (410) for a succeeded run. So the parts of a read that failed, or whose worker died mid-read, go too. The token is invalid by then, so the 410 is a second line, not a path a person reaches. **Residual:** parts outlive their attempt until the next sweep (an hour by default), and each read may hold up to `LAKANA_QUERY_LIMITS__MAX_BATCHED_RESULT_BYTES` (64 GiB) until then; a run that the lost-run sweep has not yet ended (about a lease) is not swept either; and a worker that stalls past its lease while still alive (a long pause, a network partition) can store a part after the parts sweep listed the directory, and such a part stays without a record, since parts have no write fence. Tests: `test_batch_rows_from_anyone_but_a_task_attempt_is_refused`, `test_a_part_is_served_only_to_the_submitter`, `test_parts_of_a_reclaimed_attempt_are_removed`, `test_parts_of_a_read_that_never_finished_are_removed`, `test_the_parts_directory_is_committed_before_the_first_part`, `test_an_unfinished_parts_run_is_not_a_result`, `test_a_task_read_in_parts_round_trips_and_is_swept`.
- **An expired result is deleted by what its row says, and only a person's read (M9).** `sweep_query_results` (worker housekeeping) deletes `result_location` of a `SUCCEEDED` read `LAKANA_QUERY_RESULTS__KEEP_DAYS` (30, or `forever`) after it ended, then clears the column. It takes a run only when its `origin` is `written`, `preview` or `check`, it has no `task_run_id`, `task_token_id`, `batch_rows` or `write_mode` (rows from before `origin` existed say `written` whatever they were), and its location lies under `_artifacts/queries/`: so no input of a pipeline, no table and no artifact is ever deleted by it. Results of a deleted environment stay, since it can be restored. A value that is no whole number from 1 to 36500 and not `forever` stops the worker instead of deleting. A result that cannot be deleted stays and is tried again: the pass goes on with the others, starts elsewhere in the id order each time, leaves an environment only after three failures in a row with a storage that does not answer, and logs one line per environment. A missing file counts as deleted only while the storage holds anything under `_artifacts` (`stored_results_are_there`), so a root that is not mounted never clears a run. On local storage the run's own directory under `_artifacts/queries/` goes with its result, only when empty and never through a link (`FsspecStorage.remove_empty_directory`). The route answers `RESULT_EXPIRED` (410) for a run the sweep takes (`result_can_expire`) that has no location, or whose file is missing while its storage is there, after the same access check as before and without an export event, so it tells nothing about another person's query. The count query of a check stores no rows and answers 409, never "expired". **Residual:** a result outlives its period by up to one `LAKANA_RUN__SWEEP_INTERVAL`; a whole result that a Python task read (`origin` `task`) has no expiry. The pass reads 1,000,000 queries of one environment in 0.17 s (PostgreSQL 16, nothing expired), so it has no index of its own. Tests: `packages/lakana-core/tests/test_query_results_sweep.py`, `test_a_result_past_its_kept_period_is_410_and_the_query_stays`, `test_a_result_whose_file_is_gone_before_its_run_says_so_is_410`.
- **A task-token caller is further scoped to its own token.** `QueryRun.task_token_id` records which token, if any, submitted a run (`None` for a PAT). A task-token-authenticated caller's `get_query_run` additionally requires `QueryRun.task_token_id` to match its own token's id, so it cannot read a run its principal submitted through a PAT or a different task token. A PAT caller sees every run its principal submitted regardless of which token, since a PAT is not itself scoped to one.
- **Cancel follows the read rule, plus one role.** `QueryService.cancel_query` lets the run's submitter cancel under exactly the rule of `get_query_run` (including a task token's own-runs scope), and a holder of `MANAGE_ENVIRONMENT` on the environment cancel anyone's run, with a personal token only: a task token never takes the manager's path, whatever its principal holds. `permits` only chooses the path; `authorize(MANAGE_ENVIRONMENT)` is the gate and what is audited (`QUERY_CANCELLED`, for each accepted request, not for a run that had ended). Everyone else gets the answer of the status read, a 404 (a 403 only where a read is a 403), so the route reveals nothing about a run the caller cannot read. That refusal is audited, for a run that is somebody else's and for one that does not exist alike (`AUTHORIZATION_DENIED`, `reason: not_submitter`, through the denial limiter of `AuditingAuthorization` like the other refusals that go beyond the wrapped service); the row differs in nothing the caller can observe and is readable only with `READ_AUDIT_LOG`. A missing environment records nothing. The route (`POST /api/v1/environments/{env}/queries/{id}/cancel`) adds no check of its own.
- **A wait reason adds no read and reveals only counts.** `waiting_for` (`lakana_core.runs.waiting`) travels inside responses that existing reads already authorize: a query's status (and the cancel's answer to the submitter) under the submitter rule above, and a task of a run under `READ_ENVIRONMENT` as before. A caller who may not read the run gets the same 404 and no field. `QueryService.waiting_for` takes a run that the caller has already been allowed to read and issues no statement for any status but `QUEUED`. What it reveals, on purpose: `workers` (how many alive workers take this run's kind of work) and `ahead` (how many queued queries and deploys of **every** environment that those workers take first are older than this query) count the whole instance, because that is the order the workers dequeue in, and anyone who may submit a query may learn how long the shared queue is. They are bare numbers, computed with `COUNT`; no id, name, SQL text, host, principal or environment of anyone else's work is read into them, and a test pins that the body holds only numbers and this run's own data. A task's `upstream` holds names of assets of the same run, which the caller can already read in that run. The counts are estimates: a worker that died counts as alive (and busy) for up to one lease, a draining worker counts as free, and so does a worker whose own claim gate is closed (no heartbeat for a lease, not yet counted lost). A task's `upstream` list is capped at 50 names with `upstream_count` beside it, and the sentence escapes the names it quotes (`identifiers.shown`).
- **A failure code adds no read and reveals only a category.** `failure` (`code`, `cause`,
  `next_step`) on a task, on an attempt of the task log, and `failed_tasks` on a run travel inside
  the responses that `READ_ENVIRONMENT` (or `RUN`) already authorizes, and a caller who may not
  read the run gets the same 404 and no field. The cause and the next step are fixed sentences from
  `lakana_core.runs.failures.FAILURES`, written without any value of the run, so they leak nothing
  the free text does not; the code names a category of what the stored `error_message` already
  says (a refused credential is `secret_refused`, never its name; the index and secret names stay
  in the free text, which is redacted as before). `failed_tasks` is a `COUNT` over the run's own
  tasks. The code is chosen by the worker and the scheduler from the exception class or the call
  site, never from the text of a message.
- **The query list follows the cancel's rule and shows less than the status.** `QueryService.list_queries` (`GET /api/v1/environments/{env}/queries`) chooses its path as `cancel_query` does: a holder of `MANAGE_ENVIRONMENT` on that environment who authenticated with a personal token (`permits` chooses the path, `authorize(MANAGE_ENVIRONMENT)` is the gate) sees every row of that environment; everyone else is authorized with `SUBMIT_QUERY`, exactly as the status read, so a caller with no right on the environment gets that read's 403 (or 404 for an instance administrator and a missing environment), and sees only the rows their principal submitted (a task token: only its own token's). The rows of others are absent, not redacted, and no count or "N more" line includes them, so the list is no oracle for whether a query exists; the only figure drawn from other people's work is the wait reason's `ahead`, the instance-wide count above. A row holds `id`, `submitter` (the principal's name, `null` for a deleted one), `kind`, `target`, `status`, the three times, `error_cause` and `waiting_for`; **never** the SQL text, bound values, the error message, lineage, the result location or the worker (the SQL column is not even selected, and a test asserts the key set of the row and of the response). A manager therefore sees another user's query in the list and still cannot read it: the status route stays submitter-only. `target` (the dotted name of the table a write or maintenance run points at, as submitted) is shown to a manager without a `READ_TABLE` check, because the row is the environment administrator's overview; a table name is not table data. Reasons are computed for `QUEUED` rows only, from one read of the workers and one of the queued times (the oldest 10,001; beyond that the sentence says "more than 10000"), so the cost does not grow with the number of rows; the ended read (`--ended`) is served by the index on `query_runs (environment_id, finished_at)`. A manager's page that shows another principal's query, or that filters on another `submitter` (even when it finds nothing), writes `ACTIVITY_VIEWED` (`view: queries`, below); a page of the manager's own rows, a filter on the manager, every non-manager and every task token write nothing; a refusal is recorded exactly as the status read's is. The route adds no check of its own.
- **A privileged view of other people's activity is audited, once per person, token and window, and fails closed (#88).** `lakana_core.audit.views.record_view` writes `ACTIVITY_VIEWED` for the manager path of `list_queries_page` (`view: queries`, environment scope), for `table_health` when `readers` is shown (`view: table_readers`, table scope) and for an administrator's read of someone else's private saved query (`view: saved_queries`, environment scope; see "Saved queries"); `view: audit_log` (instance scope) is written by `AuditService.query` for reads of the audit log (see "Audit log"); `view: raw_files` (environment scope, targeting key `{"path": folder}`, so every folder read is recorded once per window whoever's files it shows) by `CatalogService.list_raw` (see "The listing of `raw/`" below). Nothing is written when the answer holds no other principal's activity and the targeting key is `None`; a deleted submitter (`principal_id` NULL) counts as someone else. The instance `ADMIN` is not exempt. **Dedup** is a lookup in `audit_events` for a row of the same principal, view, scope (the four `securable_*` columns) and targeting key within `LAKANA_AUDIT__VIEW_WINDOW_MINUTES` (default 60, 1 to 1,440), served by `ix_audit_events_event_type_principal_id_occurred_at` (migration `0046`); the cursor, the status filter, `include_ended`, `limit` and `days` are not part of the key, so paging and polling write nothing more; another environment, table or `submitter` is another row. Two concurrent first reads may both write a row (no lock: the window saves rows, it never loses one). **Detail:** `view`, `filters` (those of the first read in the window; for queries the effective `include_ended`, true when `since` listed the ended runs, `status`, `origin`, `since` in ISO 8601 UTC when given, and `limit`, pinned by `test_a_managers_list_with_since_and_origin_records_them_and_the_ended_runs`), `rows_shown`, `others_shown`, `distinct_others`, `targeting_key` (`{"submitter": name}`, `{"principal_id": id}` for the audit log, or `null`); never the names of the people seen, row ids or SQL (pinned by `test_view_audit.py`). **Fail-closed:** the lookup and the row run on a session of their own (`sessions_like`, the service session's bind, never its transaction) that commits before the answer is built; any exception there becomes `AuditUnavailableError` (503, `Retry-After: 5`, the message names the cause by its exception class only and says the read was refused), and the activity is never returned. `LAKANA_AUDIT__VIEWS_ENABLED=false` turns it off. The rows are readable with `READ_AUDIT_LOG` only.
- **The query list across environments applies each environment's own rule, in one condition.** `QueryService.list_all_queries_page` (`GET /api/v1/queries`) without `environment` reads the live environments once and asks, in one `permits_each` batch, `SUBMIT_QUERY` on each and, for a personal token only, `MANAGE_ENVIRONMENT` (a task token never takes the manager's path, exactly as the per-environment list). The rows are kept by one SQL condition: `environment_id IN (managed) OR (environment_id IN (own_only) AND principal_id = caller [AND task_token_id = the token])`. So a person never sees another's run in an environment they do not manage, and an environment where they hold neither right contributes no row and no error: the route is never a 403 or a 404, so it says nothing about which environments exist beyond the caller's own. With `environment` it is the per-environment list itself (its 403, 404, rows and cursor). Its cursor names the list `all-queries`, so a cursor of one list is refused by the other. A manager's page is audited per managed environment through the same `_audit_listing` (`ACTIVITY_VIEWED`, `view: queries`, the environment as the object), with only that environment's rows of the page; an environment of own rows only, or not managed, writes nothing. The rows carry `environment` and `origin` and still never the SQL. `origin` and `since` (both lists) are filters that only narrow: `origin` is parsed against `QueryOrigin` (422 for another value) and `since` must carry a time zone (422 otherwise); `since` widens only the age of the ended part (and, given, lists that part without `include_ended`), never whose rows are shown. Tests: `test_the_cross_environment_list_pages_every_row_once_across_environments`, `test_the_cross_environment_list_skips_environments_you_may_not_query`, `test_a_managers_cross_environment_page_audits_each_environment_with_others_rows`, `test_a_task_token_sees_only_its_own_runs_across_environments`.
- **A sort of the query lists shows the same rows (#856).** `sort=created|status`
  (`QUERY_SORTS`) reads the rows of the list's own order in one statement: the same visible
  conditions (the manager's environments, else the caller's own runs and token), the same filters,
  and the condition of each part the order would list (`_read_sorted`, `or_` of the parts), so it
  never adds a row and the same `_audit_listing` records a manager's page. It sorts by the time
  submitted and the stored state, never by the SQL text. Pin:
  `test_a_sort_orders_the_same_rows_across_the_parts_one_a_page`.
- **The query environments name only where the caller may submit.** `GET /api/v1/queries/environments` (`QueryService.query_environments`) answers the name and `is_protected` of each live environment where one `permits_each` batch says the caller holds `SUBMIT_QUERY`; an environment where they hold only other rights is absent, and the answer for a caller with no right is `[]`, never a refusal. Test: `test_query_environments_lists_where_you_may_submit_with_protection`.
- **The listing of `raw/` is the registration's right, confined and audited (#672).** `CatalogService.list_raw` (`GET /api/v1/environments/{env}/raw`, `lakana raw list`, Browse… in New external table) answers only a caller with `CREATE_TABLE` on an existing namespace of the environment (`raw_browse.may_browse_raw`, one `permits_each` batch, nothing audited for a yes or no; a task token is narrowed there as registration narrows it); without it, `authorize(CREATE_TABLE)` on the environment refuses (and records `AUTHORIZATION_DENIED`), and when that passes (an environment-wide right with no namespace to use it in) `BROWSE_REFUSED` refuses all the same, both before any storage read (pinned by `test_without_the_right_to_register_anywhere_nothing_is_listed` and `test_a_right_that_reaches_no_namespace_is_refused_with_the_next_step`). It reads, so `ProtectedWriteGuard` is not asked. The folder passes `parse_raw_folder` (only `raw` or below; no leading `/`, no empty, `.` or `..` part, no NUL, at most 1,024 characters) and `confine_to_root`; `Storage.list_children_page` reads one level and never holds a whole folder (S3: one `ListObjectsV2` with a delimiter, `StartAfter` and `MaxKeys`, following `IsTruncated` at most ten times, folder markers and the empty name of `//` dropped; local: the directory's names streamed through `heapq.nsmallest`, `stat` of the returned files only, no symlink; any other backend refused with `UNBROWSABLE_MESSAGE`, pinned by `test_list_children_page_of_a_huge_local_folder_keeps_only_a_page_in_memory`). The cursor carries the key as hex (`encode_raw_cursor`), so any stored name resumes, and is refused past S3's 1,024-byte key; a local name that is not UTF-8 is left out (`shown_name`). A claiming table is named in its dotted display form. An entry inside a claim (`claim_covers`: the claim's own folder or below) is marked; the claiming table is named only with `READ_TABLE` on it, asked once per page. Names and sizes of files in other tables' folders are shown to every such caller: the maintainer's choice on #672, stated in `docs/security/threat-model.md`, "Browsing raw/". Each read writes `ACTIVITY_VIEWED` (`view: raw_files`) before the answer, failing closed as above; a storage that refuses or does not answer is `StorageRefusedError`/`StorageUnavailableError` (502/503) with a message that names no path or host.
- **Host names and process ids appear only in the worker list.** `GET /api/v1/workers` (`RunService.list_workers`) is authorized like `GET /api/v1/scheduler`: `MANAGE_ENVIRONMENT` at instance scope, nothing else gets a row. It shows each worker's id (which contains its host name and process id), host, version, times, `alive` or `lost` by the same comparison every sweep and wait reason uses, and the ids of the runs it carries; never SQL, a name or an environment of the work. No query list, wait reason or status carries a worker's id, host or pid.
- **The cap per principal (M5c3c) is fairness, not a security boundary.** `LAKANA_QUERY_LIMITS__RUNNING_PER_PRINCIPAL` (`auto` or a whole number of 1 or more) keeps one principal from taking every interactive worker: a worker passes by the queued ad-hoc runs of a principal that already has the cap `RUNNING`, and they start when one of its own ends. Nothing is refused or stopped, and it protects no data: a principal who can submit queries can submit them at any rate, and the query isolation does not rest on it. What is counted: the principal's `RUNNING` runs that are interactive (`lakana_core.runs.pools.is_interactive`: ad-hoc reads and writes, view creation, a query with an unbound task token), over every environment; never a task's write, a Python task's input query or maintenance (a pipeline never waits behind the cap, which is also why a Python task cannot deadlock on it); a run whose principal was deleted (`principal_id` NULL) is never counted and never capped. **The condition lives in the statement that acts.** The poller's list of capped principals (`pools.running_by_principal`) is only a hint that spares a dequeue; the claim's start update carries "this principal has fewer than the cap `RUNNING` interactive runs" itself (`pipeline._start`, `pools.under_cap`) beside the unchanged `_claimable_by`, and its row count decides. A claim that the cap refuses matches no row: nothing is executed, written, audited or logged, the transaction ends and the run stays `QUEUED`. **Exact under concurrency.** Under READ COMMITTED two start updates for two runs of one principal share no row, so each would count the other's uncommitted start as absent. The claim therefore takes a Postgres advisory transaction lock with two integer keys (`pools.CAP_LOCK_KEY` and 32 bits of the principal's id, both cast to `integer`, the form of `DeployService._lock_ownership` made unambiguous) right before the update and in the same transaction; the second claim waits for the first's commit and its statement then counts it. Two principals whose ids share 32 bits only wait for each other's claim, never wrongly refuse one. The principal's row is not used as the lock: deleting a principal sets `query_runs.principal_id` to NULL, and a row lock there could meet that delete in a cycle. The lock order is the run's row (taken with `SKIP LOCKED`, never waited for), then the advisory lock, then nothing; the sweep, the enders, the cancel and the write fence never take it. On SQLite the count and the update are one statement of the one writer. **Exactness relies on PostgreSQL's default isolation level, READ COMMITTED**: the code sets none, and an instance configured with `default_transaction_isolation = 'repeatable read'` would not be exact. **The lock's wait is bounded:** `SET LOCAL lock_timeout` (`pools.CAP_LOCK_TIMEOUT_SECONDS`, 5 s, the value of the catalog's locking read) is issued right before it and ends with the claim's transaction; a timeout is a refused claim (rollback, the run stays `QUEUED`, nothing audited, one DEBUG line), so a claimer frozen between lock and commit cannot block every worker for that principal; and the polling loop then passes that principal's ad-hoc runs by for 30 s (`poller.PassedBy`, `PASS_BY_SECONDS`, in the loop's memory, never in the module; pipeline work is never passed by), so the same oldest run is not retried at once and other principals' queries are not held behind it. A running query whose worker died still counts until the sweep ends it (about a lease); in local mode (one worker) a crashed worker's leftover `RUNNING` query therefore holds its user at the limit until then (about a minute). **What a capped principal learns:** nothing about anyone else. It sees its own query waiting; the hint, the lock and the count are internal to the worker, and no answer to a caller carries another principal's count.
- **What the two wait reasons of M5c3c reveal.** `no_worker_of_kind` and `user_limit` add no read, no action and no route: they travel inside the responses above under the same authorization, and a caller who may not read the run gets the same 404 (a test compares the answer for another principal's capped query with that for an id that does not exist). `no_worker_of_kind` carries `workers` (0) and `other_workers`: counts of the whole instance, as `workers` is, and no worker id, host or `takes` value of any one worker. `user_limit` carries `running`, **the reader's own** number of `RUNNING` ad-hoc queries (every environment, also for a task token of that principal: the token acts as the principal), and `limit`, the instance's limit now (the same `pools.cap_for` the workers use; the status read never computes it a second way). A manager who lists another principal's queued row reads `limit` and the sentence `Its submitter has reached the limit of N running queries per user; it can start when fewer than N of theirs are running.`: they learn that the principal has reached the limit across the instance, never how many queries that principal runs, and the sentence is the same at the limit and above it, so it does not even tell which of the two holds. Who is the reader is decided in the service from the caller's id and the row's `principal_id` (`own = row.principal_id == caller`), never from a request parameter; `QueryService.waiting_for` reads as the run's submitter, and no path hands it a `QUEUED` run of another principal: the status read is submitter-only, and the cancel of a queued run (a manager's included) answers with the run `CANCELLED`, which has no reason (a test pins the manager's cancel). `user_limit` is said only while a worker that takes interactive work is free, so a one- or two-worker installation shows the busy sentence as before. The counts read for these reasons (`pools.running_count`, `pools.running_by_principal`, `alive_workers`/`with_work`) are `COUNT` and `DISTINCT` over columns that hold no text of anyone's work. A pipeline task and a deploy are never capped, and a deploy gets no reason in this element. Since #92 a queued deploy has `waiting_for` on the single read (`DeployService.get`; the history computes none), from the same counts: no worker or run content is read, the same READ_ENVIRONMENT/DEPLOY authorization as the status applies, and it can say only `no_worker`, `no_worker_of_kind`, `workers_busy` or `starting`.
- **The JSON page of a result falls under the same rule.** `GET …/queries/{id}/result?format=json` reads the run through `QueryService.get_query_run` before anything else, exactly as the Arrow result does: another principal's run, and one that does not exist, are the same 404, and the `masked_columns` and `preview` the page carries go to the submitter only. A conversion slot is taken only after that read and the 409s and 422s, so a caller who may not read the run never holds one (`test_another_principal_gets_404_for_a_preview_result`; with the limiter full, `test_a_full_limiter_does_not_make_another_principals_run_a_503`).

## Saved queries (M7 part 4)

A saved query is SQL text under a name in an environment, owned by one principal, `private` or `everyone`. It is only text: running it is `POST …/queries` by the runner, with the runner's rights, never the owner's. `lakana_core.catalog.saved_queries.SavedQueryService` decides everything; the routes (`api/platform/saved_queries.py`) add only the statement length check (`check_statement`, 422 as for a submitted query) before it.

- **Who sees a saved query (S2).** The owner always, with or without `SUBMIT_QUERY` today (so they can clean up); an `everyone` query, whoever holds `SUBMIT_QUERY` on its environment, so nobody sees a query they cannot run; an instance administrator (`acts_as_instance_admin`, personal token or session, never a CI token) every one. Anyone else gets `No saved query {id} in {env!r}.`, the same 404 as for a missing id, so the route is no oracle for another person's private query. A soft-deleted environment hides its saved queries (404, and absent from both lists); a restore shows them again. A task token gets 403 on every route and on both lists; the check comes before any read. The one thing that comes earlier is the routes' SQL length check on POST and PUT (`check_statement`, before the service is called), so an over-long SQL from a task token is a 422, not a 403.
- **The SQL of a private query is protected as the audit log's query text is.** An administrator sees the name, owner and environment of someone else's private saved query and may delete it, but reads its `sql` only with `READ_QUERY_TEXT` on the instance, which the `ADMIN` role does not carry. Without it the answer **has no `sql` key** (`SavedQueryOut` is built with `sql` unset and the routes use `response_model_exclude_unset=True`; it is absent, never `null`) on the item. The reason: a person's query can hold literals, names and comments they would not show an administrator, and administering the instance must not by itself show what everyone wrote. The right is asked at most once per request, and only for a private query of someone else. Tests: `test_an_admin_reads_a_private_query_without_its_sql_key` (route), `test_an_admin_sees_a_private_query_without_sql_and_may_only_delete` (service).
- **Lists carry no SQL, for anyone (#692).** The items of both lists have no `sql` key, the owner's included; only reading one saved query (`get`) returns it, under the rule above. The list's one statement selects every column but `sql_text` (`_LISTED` in `lakana_core.catalog.saved_queries`), keeps the caller's rows by the visibility condition and the cursor's position together, and cuts the page with `LIMIT`; a cursor only narrows the set. Do not add the text back to a list: `test_a_list_reads_no_sql_text_and_the_same_statements_for_many_queries` fails on any list statement that names `sql_text`, and `test_the_lists_show_no_sql_even_to_the_owner_and_reading_one_does` on any list item with `sql`.
- **What each may do (S3).** `actions` on each item: the owner `["update", "delete"]` (only `["delete"]` once they have lost `SUBMIT_QUERY`, because an update asks for it now), an administrator who is not the owner `["delete"]`, anyone else `[]`. The routes enforce the same: PUT by anyone but the owner is 403 (`Only the owner of a saved query can change it; save a copy under your own name instead.`), DELETE by anyone but the owner or an administrator is 403. A person who does not see the query gets the 404 first, so the 403 only ever reaches someone who already sees it.
- **The cross-environment list asks every right in one batch (S2).** `GET /api/v1/saved-queries` reads the live environments once, asks `SUBMIT_QUERY` on each in one `permits_each` batch and keeps the rows by one SQL condition (own, or shared in a queryable environment, or all for an administrator), so an environment where the caller sees nothing contributes nothing and the route says nothing about which environments exist. With `environment` it is the per-environment list, with its 403 and 404 (404 for an unknown name). The cursor names the list (`saved-queries` or `all-saved-queries`); a cursor of the other is a 422.
- **A deleted principal (S5).** Lakana deactivates principals and never deletes them; only an operator's SQL does. Then `private_owner_id … ON DELETE CASCADE` removes the person's private queries, and `owner_id … ON DELETE SET NULL` keeps their shared ones with `owner: null` and `former_owner: true`; only an administrator may delete those, and no one may update them.
- **Audit never holds the SQL.** `SAVED_QUERY_CREATED`, `_UPDATED` and `_DELETED` are written in the change's own transaction with the environment as the securable and the detail `{id, name, visibility, owner}`; a refused change writes none.
- **An administrator's view of someone else's private saved query is audited, once per window, and fails closed (#88).** When an answer of `get` or `list_page` holds at least one private saved query of another principal (seen only because the caller is an administrator), `record_view` writes `ACTIVITY_VIEWED` (`view: saved_queries`, the environment as scope, targeting key `null`) before the answer is returned: one row per environment shown on a page of the cross-environment list. The detail is `filters` (`{limit}` for a list, `{}` for one by id), `rows_shown`, `others_shown` (the other people's private queries shown), `distinct_others`; never a name, an id or SQL. The owner's own reads, shared queries and a page without someone else's private query write nothing. If the row cannot be written the read is a 503 and returns nothing. Tests: `test_an_admins_read_of_someone_elses_private_query_is_audited_without_sql`, `test_reads_without_someone_elses_private_query_are_not_audited`, `test_an_admins_read_that_cannot_be_audited_returns_nothing`.
- **SQL with a NUL character is a 422** (`A saved query's SQL cannot hold a NUL character.`), so Postgres, which stores no U+0000 in text, never answers 500. `lakana query saved show ID --sql` prints nothing and exits 8 when the SQL holds a control or invisible character, since printing it escaped (`safe_source`) would hand `lakana sql -` another query.

## Preview and Defined in (M7 part 3a)

| Action | Needs | Notes |
|---|---|---|
| `POST …/tables/{name}/preview` | `READ_TABLE` first, then `SUBMIT_QUERY`; no run context or task-kind token | The server builds `SELECT * … LIMIT 100`. The run is bound by `preview_table_id`, which only `submit_preview` sets. The worker compares the id of the object the `FROM` names, before `expand_views`. Status and result: the submitter only; cancel: the existing rule. |
| `masked_columns` on a query result | the submitter only | **Loosening:** names the columns masked for the reader (`{table, column}`), recorded by the worker from what it applied; never the expression, id or subject. The same reasoning as health's `values_hidden`. Row filters are not named. On the JSON page the list is written through the page budget; entries that do not fit are left out and counted in `masked_columns_cut`, never cut inside. |
| `GET …/queries/{id}/result?format=json` | the submitter only | At most 1,000 rows (100 for a preview). A bounded writer stops inside a cell at 64 KiB and inside a row at 4 MiB a page, the first row included (`{"cut": true}`, `row_cut`). Strings are pre-cut in pyarrow, and the page is UTF-8. Binary is never sent. 4 concurrent conversions per process (`503` beyond) and 1 per principal (`429` beyond). |
| `GET …/queries/{id}/result?format=csv` and `xlsx` | the submitter only | The whole result, never cut. Nested values as JSON text, binary as `\x` hex; NULL empty. xlsx: one sheet, refused (`422`, `XlsxRefused`) past 1,048,575 rows, 16,384 columns or 32,767 characters in a cell; integers past 2^53−1, decimals past 15 digits, floats its 16 digits do not hold, NaN and infinity as text. Written slice by slice (`result_files._slices`); past 8 times `LAKANA_QUERY_LIMITS__MAX_RESULT_BYTES`, or 64 MiB of memory for one row (`ROW_BYTES`), refused (`422`, `ResultFileRefused`). The worker counts a result at its decoded size (`lakana_core.result_size`) and, once per result, its column names, types and their metadata (`MAX_SCHEMA_BYTES`, 64 MiB; for writes and views too); the files of a result in parts also count as stored, against `max_batched_result_bytes`; the server checks the same limit on the end of a stored file before it reads the file, for JSON pages too. 2 files per process and 1 per principal prepared at once; `503` beyond. Audited as `QUERY_RESULT_EXPORTED`. |
| `GET …/tables/{name}/definition` | `READ_TABLE` | Path, line, commit and link of the current version; no path, commit or version parameter. **Loosening:** a reader of the table sees the repository's name and HTTPS browse URL without `READ_ENVIRONMENT`. A `local` path is never shown. |
| `GET …/tables/{name}/definition/file` | `READ_TABLE`; for `content` also `READ_ENVIRONMENT`, read on every table of `gate_tables`, no view among them at read time other than the file's own table, `gate_raw` false, and no applicable row filter or column mask on any of them | Served from `project_files`, never from the tarball. `passes_content_gate` takes `TableRef`s (judged as they are) beside dotted names (untrusted, parsed); "Defined in" passes the table it located as its `TableRef`. `gate_raw` is true for a connection, a quoted path (`FROM 'x.csv'`, `FROM "a.b"`) and any table function in a `FROM` item other than the guard's generators `range`, `generate_series` and `unnest` (`sql_file_references`, #591: every reader the guard knows and any DuckDB adds later, named by the path literals of its first argument, or by the function when it has none; a `postgres_`, `mysql_` or `sqlite_` function only by its name, since its argument may be a connection string). One `restricted` reason for every failed condition. `SOURCE_VIEWED` once per window, fail-closed. The CLI escapes C0, C1, `Cf`, U+2028 and U+2029. The UI renders text nodes only and marks C0, C1, `Cf`, U+2028 and U+2029 (`DefinedIn.test.tsx`: `renders_html_as_text`, `marks_control_and_bidi_characters`). |
| `GET …/project-versions/{id}` (#560) | `READ_ENVIRONMENT`; an asset's or check's `sql` and `normalized_sql` also need `passes_content_gate`, per file | `DeployService.job_version`. It asks `ContentGate` (#589): each file judged as `passes_content_gate` judges it (`test_the_batched_gate_decides_every_file_as_the_gate_did_before` compares it with a copy of the earlier function over every condition), but the `READ_ENVIRONMENT`/`READ_TABLE` answers (`permits_each`), the environment's live tables and the reader's policies on them (`PolicyResolver.resolve_each`) are read once per request, and the reference checks (`_ReadableNames`) are one `permits_each` batch; a cache never outlives the request. The `SOURCE_VIEWED` rows are written by `record_source_views` in one transaction, all or none. A version costs a fixed number of statements however many files it has (`test_a_project_version_costs_a_fixed_number_of_statements_plus_one_per_file`). An asset is judged on the version's own `project_files` row (by table and path): none, or another `gate_version`, is `not_recorded` before any other condition, as in "Defined in"; a check on its table and the tables its SQL names (read again from the SQL), with `gate_raw` from `sql_file_references` over that SQL, a string `path`, and `defines=False`: any view in its gate refuses, its own table included, since a check's gate set does not list a view's base tables. Every entry carries `content_reason` and `content_message` (the "Defined in" sentences, `null` when shown); a withheld entry keeps everything else the older rules leave (`references` and `lineage` stay for a reader of every referenced table). `SOURCE_VIEWED` per shown file, table scope, the same window and dedup as "Defined in" (a reader, table, commit and path, so an asset file and each check file of one table get a row each, and "Defined in" shares the asset file's row), on `sessions_like` sessions; any failure is 503 and nothing is returned. A version deployed before 0077 shows no asset's SQL to anyone until a redeploy; its checks' SQL is judged by the check rule above. |
| `GET …/tables/{name}`, `GET …/tables`, the two description routes (#587) | `READ_TABLE`; a view's `sql` also needs `READ_TABLE` on every reference (else `hidden_references`, as before) and `passes_content_gate` | `CatalogService._gate_view_sql`, only when the route passes `view_sql_window_minutes`; an internal caller of `describe_table` (`None`) gets no SQL and writes nothing. The gate set is each reference as a `TableRef` built from its row, looked up by its stored id (a dropped one already hid the SQL in `_describe_row`), never its dotted name read again: a namespace part from before dots were refused would split into another, missing table and skip its policies, `gate_raw` from `sql_file_references` over the SQL, and `defines=True` (the view itself may be a view; a referenced view refuses). A refused reader keeps `references` and gets `content_reason` `restricted` with `RESTRICTED_MESSAGE`. A shown text is first recorded as `SOURCE_VIEWED` with `{"view_sql_sha256"}` (`record_view_sql_view`; once per reader, view and text in the window; fail-closed 503). The digest is content (`Hiding.WITHHELD`). |
| Source map at deploy | written by the worker in `record_deploy`, both branches | `git archive` runs with `* -export-subst` in `$GIT_DIR/info/attributes` (`export-ignore` unchanged). A reused version writes a row only for a missing or stale `gate_version`, and only when the text matches the manifest (`normalized_sql` or the Python source digest). A foreign key to the texts (`ON DELETE RESTRICT`); the text insert locks the row and the sweep skips locked rows. C0 and C1 controls in asset files are refused at deploy (breaking, see the release note). Unreferenced texts are swept. |
| Residuals | — | (a) "Defined" is bound by the table's current name, as descriptions are; the content gate makes this no wider than `DeployService.job_version`. (b) Closed by #560: `DeployService.job_version` applies the same gate and audit. Left: a version is judged under today's grants and policies, so an old version's SQL is shown to whoever passes the gate now; `lakana check rows` no longer puts a check's SQL into the caller's query text or error messages (#588; the worker reads it by the result). A view's SQL in `table show` follows the gate since #587. (c) A credential typed into a project file: since #561 its value is shown as `••••` wherever a stored file is shown ("Credentials in project files" below); one gitleaks' rules miss stays visible to callers who pass the content gate. (d) Comments and literals in a shown file are shown. |

The preview route asks for no step-up: it is a read under the caller's own rights, like `POST …/queries` (`NO_STEP_UP` in `test_step_up_routes.py`). The conversion slot (`ThreadSafeConcurrencyLimiter`, one `threading.Lock` over the total and the count per principal, because the route runs in the thread pool) is given back once the page's bytes are built, before they are sent, and also when the conversion fails.

## Credentials in project files (#561)

A deploy scans the project files of its commit for credentials; Lakana hides each matched value
wherever it shows a stored file or a text from one. Decided by the maintainer on 1 Dec 2026;
review of PR #898 on 2 Dec 2026.

| Part | What it does | Notes |
|---|---|---|
| Rules | `lakana_core.projects.credential_rules`: gitleaks' default `config/gitleaks.toml` of release 8.30.1, vendored unchanged in `projects/gitleaks/` with its MIT licence (`GITLEAKS_SHA256` pins the file; the security workflow's gitleaks is the same release), compiled by RE2 (`google-re2`, BSD-3-Clause, RE2 and Abseil linked statically) and run as gitleaks' detector does: keywords first, `secretGroup` or the first group that matched, entropy above the rule's, the global and the rule's allowlists, a rule's `path`, generic findings dropped where a specific rule found the same secret. Plus Lakana's one addition, `url-credentials` (a password inside a URL; no gitleaks rule finds a connection string), decided by the maintainer on 2 Dec 2026: the password needs at least 8 characters and an entropy of at least `URL_PASSWORD_ENTROPY` (2.5 bits a character, inclusive; round 2), the user may be empty (`redis://:pw@host`), and `URL_PLACEHOLDER` is passed over (`${VAR}`, `$VAR`, `$(VAR)`, `{{ }}`, `{name}`, `#{name}`, `%(name)s`, `%VAR%`, `:name`, `<…>`, runs of `*`, `x`, `.`, password, changeme, secret, example). | Every one of the file's 525 patterns compiles under RE2 unchanged. RE2's time is linear in the text, so no file can make a scan backtrack (`test_a_scan_of_a_hostile_file_of_1_mib_is_bounded`). Not ported: decoding (base64/hex/percent text is not scanned again) and `gitleaks:allow`. No binary: a second program in the image and a subprocess per deploy. |
| What is scanned | `scan_archive` over the deploy's `git archive` tar: `lakana.yaml`, `pyproject.toml`, everything under `assets/`, `checks/`, `translations/`, `glossary/`; regular files only (a symlink is never followed), at most `MAX_FILE_BYTES` (1 MiB; a larger file is warned about once, "too large to scan for credentials"), UTF-8 only (others warned about). `should_stop` is asked between files. | The tar is read in memory with `tarfile`, never extracted. |
| Deploy | Worker (`lakana_worker.deploy._deploy`), after `lakana.yaml` is parsed. `secrets_scan.on_match: warn` (default) adds one warning per flagged line (`WARNINGS_SHOWN` at most, then a count) first among the run's warnings; `block` (per environment, `lakana init` writes it for `prod`) adds a `ProjectIssue` per line, so the deploy and a dry run fail. | The record (`ScanRecord`: rule set, allow list, `found` with `excused`, never a value) is stored on the run and on the new or reused version. Readers of the run see `credentials` (path, line, rule, excused). |
| Stored spans | The worker also scans every text Lakana will show of the version (`credential_texts.version_texts`: each recorded file's text keyed with its path; the manifest's `config` strings, each asset's `sql`, `normalized_sql` and `metadata` strings, each check's `sql` and `description`) and `record_deploy` stores each text that has a span in `credential_texts`, keyed by `text_key` (SHA-256 of path, NUL, text), as `[start, end, rule, inline]`. A text over 1 MiB gets one span over all of it. | A row is never changed: the same text gives the same spans. |
| Hiding | A read never runs a pattern on a version's text. A text without a stored row has not been scanned: it is withheld (`not_scanned`; `null` in a manifest; nothing written to the catalog), never shown as it is; a redeploy that reuses a version stores the spans of that version's own manifest. `table_definition_file`, `DeployService.job_version` and the catalog texts apply the stored spans (`TextHider`, `apply_spans`): only each span becomes `••••`, never another occurrence of the value, and the count is the number of spans. `normalized_sql` is withheld when its `sql` hid a value. A version without a scan record is `not_scanned`: its files and SQL are withheld and its other strings are `null`. A view's SQL, which the catalog keeps apart from versions, is scanned once on its first read (RE2, capped) and stored, empty or not (`hide_once`); the `SOURCE_VIEWED` digest is of the SQL as shown. The catalog's project texts (description, label, column texts, their translations) are written hidden at deploy and rollback (`sync_project_descriptions` with the stored spans) and again by the sweep. | Runs after every existing gate, never instead of one. Stored files and code archives are unchanged. `secrets_scan: allow:` is applied when shown, with the version's allow list and the file's path. |
| Excuses | A comment in the file's syntax with `lakana: not-a-secret` on the match's first line (carried over to a manifest string from that file that holds the same value, so `lakana.yaml` values and header texts are excused too; since a string's stored row is shared by every version that holds it, the row keeps the unexcused spans and the version records the excused ones as `excused_texts` (`<text_key>:<start>:<end>`, digests and offsets only), applied by `TextHider` for that version alone: the same value in another commit, repository or environment stays hidden, `test_an_excuse_in_one_version_does_not_show_the_value_in_another`) (`--`/`/*` for `.sql`; `#` for `.py`, `.yaml`, `.toml`; any of them otherwise), found by plain string search; `secrets_scan: allow:` globs (≤ 200, ≤ 500 chars, no `/` start, no `..`, no backslash or hidden character) matched folder by folder with a two-pointer wildcard match per folder and a table for `**`, so the time is at most the product of the lengths (`test_a_hostile_allow_pattern_cannot_stall_a_match`). `allow:` takes paths only (the maintainer, 2 Dec 2026): a value pattern from a repository could excuse any credential it matches and would have to run on every text. | Excused matches are recorded, never warned about, refused or hidden. A deployer can excuse their own line: this guards against mistakes, not against a deployer. |
| Old versions | `credential_sweep.sweep_credentials` in the scheduler worker's hourly housekeeping (300 s a run): each version of a live environment without a record, the versions environments run first, then the newest, claimed with `FOR UPDATE SKIP LOCKED`; scans its archive from storage for the findings and its shown texts from the database for the spans; records `source: upgrade`, a `stored_credentials` row per flagged line, a `credential_stored` log line, and for the version an environment runs, the catalog's texts written again hidden. The deadline and shutdown are checked between files; a version the run's deadline or shutdown stops is left whole for the next run. A version past its own two minutes is recorded `too_slow` with the findings and spans of the files it reached (`ScanStopped.partial`), so those still reach Needs your attention; its other texts read `scan_incomplete`, which says to deploy the same commit again (a new commit makes a new version). An archive gone, outside the environment's root, not a tar or a truncated or corrupt gzip is recorded `unread` (its texts are still scanned from the database); a storage that does not answer leaves the version for the next sweep. | Writes only `WHERE credential_scan_json IS NULL`, so a concurrent deploy's record wins. Nothing is blocked. |
| Needs your attention and marking rotated | `credential_stored` rows from `stored_credentials` (`stored_credentials.unrotated_groups`), for every caller who may `READ_ENVIRONMENT` there (`run_environments`), one per environment, repository, path, line and rule with the newest version and the count of versions, until marked rotated. `GET …/stored-credentials` (`READ_ENVIRONMENT`) lists the same; `POST …/stored-credentials/{id}/rotated` (`MANAGE_ENVIRONMENT`) marks every unmarked row of the group with who and when and records `CREDENTIAL_ROTATED` (repository, path, line, rule, rows; all shown fields); it asks a browser session for a fresh passkey touch (`require_step_up`, the maintainer's decision of 2 Dec 2026: a stolen session must not silence a security reminder), a token never. A row the sweep writes later for the same line is unmarked, so the group shows again. CLI `lakana stored-credential list`/`rotated`, SDK `client.stored_credentials`, the row's **I rotated it** in the web interface. | Path, line, rule and commit are what a project version already shows its readers. A mark is a person's word, not a check that the credential was rotated. |
| Residuals | — | (a) Detection is pattern matching: a credential no rule knows is neither warned about nor hidden; one split over a concatenation or encoded is missed. (b) The scan's time is linear in the text (RE2, and the dedupe of generic findings is n log n, each line's allowlist and excuse checked once), bounded per file at 1 MiB (about 3 s for a file dense with matches); the deploy's deadline is asked between files and texts, and each file is scanned once. The sweep asks its run's deadline and a version's own (`VERSION_MAX_SECONDS`) between files; a version past its own is recorded `too_slow` with what it reached and the sweep goes on, versions environments run first; a credential in a file it did not reach is not listed until the same commit is deployed again. (c) Until the sweep reaches a version deployed before this release, its files, SQL and manifest strings are withheld; the catalog's project texts of tables no current deployment declares keep the text they had. (d) The code archive in storage and the repository keep the value: rotation is the remedy, which the warning and the row say. (e) Texts outside a version's shown strings and the catalog's project texts are not scanned when shown: a glossary term's text, a model's measure description, a table property. (f) A view's SQL that its first reader's scan could not store is scanned again at the next read. |

## Catalog management (M7 part 3b)

What a deployed project defines is owned by its file in git; the catalog's own writes may not take
it over, and a rebuild is the one way to start such a table again. The entries below point to the
fuller text of each part where it already lives.

| Part | Rule | Where it is enforced and pinned |
|---|---|---|
| The git-owned rule | A table or view a current deployment builds, and an artifact it produces, cannot be dropped, renamed away or replaced by a person; a name a deployment declares cannot be created (managed, external, Iceberg `createTable`, a person's create-mode write, an upload, an undrop `--as`, a person's view). Runs still create what their project declares. Purge and break-glass do not get past it. | `lakana_core.catalog.git_owned` (`refuse_owned_drop`, `refuse_declared_name`, `refuse_owned_replace`, `undrop_refusal`, and the copy), asking `defining_file` / `defining_ref` / `owned_by_git` in `lakana_core.projects.definition` over the current manifests of the environment (one read, `deployed_definitions`, one legacy-dotted-name guard). It sits in the core services (`CatalogService`, `ArtifactService`, the write and view paths), never only in a route, so the Iceberg REST catalog is covered. Pins: `test_git_owned_refusals.py` (every refusal, the run exemptions, `test_break_glass_does_not_get_past_the_refusal`, `test_purge_does_not_get_past_the_refusal`, `test_a_legacy_dotted_namespace_is_not_taken_for_another_declaration`, `test_a_run_of_one_repository_cannot_create_a_table_another_declares`). |
| Naming the file | The repository and path are named only to a caller with `READ_TABLE` on the object (`GIT_OWNED_DROP`, `GIT_OWNED_CREATE`, `GIT_OWNED_RENAME`, `GIT_OWNED_REPLACE`, `GIT_OWNED_ARTIFACT_DROP`). Everyone else gets a fixed text (`GIT_OWNED_HIDDEN`, `GIT_OWNED_RENAME_HIDDEN`, `GIT_OWNED_ARTIFACT_HIDDEN`) that reveals neither that the name exists nor where it is defined. The same rule governs the rebuild's answer (`path` is `null` without `READ_TABLE`) and `defined_by`. | `git_owned_refusal` asks `READ_TABLE` once the name is found to be declared. Pins: `test_a_caller_who_may_not_read_the_table_is_not_told_the_file`, `test_a_create_under_a_declared_name_hides_the_file_from_a_caller_who_may_not_read_it`, `test_a_rename_away_hides_the_file_from_a_caller_who_may_not_read_the_table`, `test_an_upload_hides_the_file_from_a_caller_who_may_not_read_the_name`, `test_a_person_replacing_a_project_view_without_read_is_not_told_the_file`, `test_rebuild_names_the_file_only_to_a_caller_who_may_read_the_table`, `test_a_read_granted_on_the_table_itself_names_the_file`. |
| Rebuild | `TableRebuild.rebuild`: `DROP_TABLE` on the table, then `RUN` on the environment, then step-up, the reason (10 to 500 characters, one line), the protected-environment guard (`DROP_TABLE`, break-glass in a protected environment), then the lookup. Only a table a deployment builds (or a table under an artifact asset's name) is rebuilt; an artifact is refused. The drop, the run's insert and `TABLE_REBUILT` are one transaction: an active run of the project (any run of its repository in the environment) means nothing is dropped, and a failure rolls back the run as well. The selection names exactly the table's asset (a name no new table may have, so one with a glob character, is refused before the drop). The drop keeps the undo period, so `undrop` restores the old table. | `lakana_core.catalog.rebuild`. Pins: `test_rebuild_needs_drop_table_and_run`, `test_rebuild_while_a_run_is_active_drops_nothing`, `test_rebuild_in_a_protected_environment_needs_break_glass`, `test_rebuild_in_a_protected_environment_without_a_run_principal_drops_nothing`, `test_a_name_with_a_glob_character_queues_only_its_own_asset`, `test_a_selection_of_more_than_its_asset_drops_nothing`, `test_a_row_gone_after_the_run_is_inserted_leaves_no_run`, `test_rebuild_of_an_artifact_is_refused`. |
| Step-up | A signed-in browser needs a recent passkey touch to drop a table (with or without `purge`), drop an artifact, delete an artifact version, delete a namespace, rebuild, and delete an environment with `purge` (#619). The check is the first thing after `authorize`, before the guard, the lookup and the git-owned refusal, so a stale session learns nothing, not even the file. Tokens are never asked. | Detail and the list of routes: "Passkeys (WebAuthn) and step-up". Pins: `test_catalog_step_up.py` (`test_a_stale_session_is_asked_for_a_touch_and_nothing_changes`, `test_a_stale_session_learns_nothing_of_the_file_that_defines_a_table`), `test_step_up_routes.py`. |
| `defined_by` | **Loosening:** a row of a table, view or artifact names the deployed file that owns it (`{repository, path}`, never the text) to every reader of the row, which is the "Defined in" location. A caller without `READ_TABLE` never receives the row. | "The catalog list (M7 part 3a)", the `defined_by` row. |
| `actions` | The words (`drop`, `rebuild`, …) the reader's rights allow, from one `permits_each` batch per list, no audit event. Rights only: the server decides each request again, and git ownership, protection, step-up and state still refuse. The batch asks `READ_TABLE` too, and the file is named only to a reader. | The `actions` row of the same table. Pins: `test_row_actions.py`. |
| Audit events | `NAMESPACE_CREATED`, `NAMESPACE_DROPPED`, `TABLE_CREATED` (external), `ARTIFACT_UPLOAD_ABORTED`, `TABLE_REBUILT` (with a `TABLE_DROPPED` of `reason: rebuild`), each in the transaction of its change. No detail names a repository or a deployed file's path, because the log is read with `READ_AUDIT_LOG` alone. A refused change writes no event. | "Audit log": the part 3b bullet. |
| Paged lists | Dropped tables, expiring tables, namespaces, orphans and artifacts return 100 rows by default. A row the caller may not read is filtered out before the page is cut (`page_in_order` takes only readable rows), and a forged cursor reveals nothing a plain list would not. A sort (`sort`, `order`, #856) orders only those readable rows (`page_sorted_in_python` is given them, and its cursor names the sort): it never adds a row, and a cursor of another sort is `422`. | `lakana_core.pagination.page_in_order`. Pins: the forged-cursor tests of each list, `test_an_unreadable_artifact_sorting_first_does_not_cost_the_reader_a_page`, `test_dropped_tables_sort_by_name_and_purge_one_a_page`, `test_orphans_sort_by_name_and_kind_one_a_page`. |

## Settings and Access: tokens, configuration, own grants (M7 parts 7 and 8)

- **One's own tokens (`PatService`).** The administrator is asked first
  (`may_manage_tokens`: `MANAGE_TOKEN` permitted and the `ADMIN` role): an administrator keeps
  today's path for every principal, and `issue` asks a browser session for the step-up. Anyone
  else acting on their own name through a personal credential (`principal_name == p.name`, no
  task or CI scope) may list and revoke their own tokens with a personal token or a session, with
  no step-up, since revoking removes access. They create one only with `p.session` and after the
  step-up. Any other credential is refused with `OWN_TOKEN_FROM_BROWSER`, audited as
  `AUTHORIZATION_DENIED` (`operation: issue_token`, `reason: not_from_a_browser`). Why: a stolen
  token cannot mint a replacement personal token. An administrator's token still may issue (R1, for
  review): the CLI and the bootstrap need it, and it was the rule before. Everyone else, about
  anyone else's tokens, goes through `authorize_admin_only` before any lookup, so the refusal
  never says whether the principal exists. A token has exactly its owner's rights, and
  deactivating the owner stops every token (`PatService.verify`). Pins: `test_identity_pats.py`
  (`test_a_token_cannot_create_its_owners_token`,
  `test_a_person_creates_their_own_token_from_a_fresh_session_only`,
  `test_someone_elses_tokens_are_403_whether_or_not_they_exist`,
  `test_a_self_made_token_stops_when_its_owner_is_deactivated`), `test_tokens.py`.

- **Scope of the rule.** It is "no token can create a personal token": a stolen token cannot
  mint a replacement personal token. A personal token whose owner holds `MINT_TASK_TOKEN` can still
  mint a task token (`TaskTokenService.mint`): minting task tokens stays in the CLI by the spec,
  and `MINT_TASK_TOKEN` is granted separately. Such a task token cannot outlive the personal token
  that minted it. `TaskToken.source_pat_id` (migration `0085`, foreign key `ON DELETE CASCADE`)
  names that token, and `resolve_task_token_scope` refuses the task token as soon as the personal
  token is revoked or expired or its owner is deactivated (`_minting_pat_works`, the same
  conditions as `PatService.verify`). It reads the personal token's row at every authentication
  and before the worker runs a queued query, so there is no window and no sweep, and expiry is
  covered as well. Deleting the personal token row deletes its task tokens (defensive: no code
  path deletes a PAT or a principal today). `PatService.revoke`, and the bootstrap recovery
  that revokes the bootstrap principal's earlier PATs, also revoke them in the same transaction
  (`revoke_task_tokens_of_pat`), each with a
  `TASK_TOKEN_REVOKED` event of `reason: pat_revoked` and the personal token's `pat_key_id`
  (`TASK_TOKEN_MINTED` carries `pat_key_id` too), so the rows, `GET /api/v1/task-tokens` and the
  audit log agree. `list_live` also leaves out a task token whose personal token is revoked or
  expired, or whose personal token's owner is deactivated.
  **Residual:** a task token minted before `0085` has `source_pat_id` `NULL` and lives until its
  own `expires_at`, at most `max_ttl_seconds` after it was minted. An administrator can list such
  tokens (`GET /task-tokens`) and revoke them, or deactivate their principal. The downgrade of
  `0085` first revokes every live task token whose personal token no longer works (`reason:
  pat_ended`; a token past its own expiry is left alone), so going back does not bring them back
  to life; every other task token loses its link and again lasts until its own expiry. Pins:
  `test_identity_task_tokens.py` (`test_revoking_the_personal_token_ends_its_task_tokens_only`,
  `test_a_task_token_stops_when_its_personal_token_expires`,
  `test_a_task_token_stops_when_its_personal_tokens_owner_is_deactivated`,
  `test_deleting_the_personal_token_deletes_its_task_tokens`,
  `test_a_task_token_without_a_personal_token_works_until_its_own_expiry`), `test_task_tokens.py`
  (`test_revoking_the_personal_token_that_minted_a_task_token_ends_it`), and
  `test_0085_links_task_tokens_to_their_pat_and_revokes_orphans_on_downgrade`.
- **The denial row** (`not_from_a_browser`) is written unconditionally, as `TaskTokenService.mint`
  and `revoke` do, not through `DenialAuditLimiter`.
- **Local mode.** A stolen non-administrator personal token could mint a local sign-in link, enrol
  a first passkey within `FIRST_PASSKEY_WINDOW` and then create a personal token. Local mode is
  single-machine and that passkey is already a persistent credential. The last hop is new: before
  this change a non-administrator could never create a personal token, and with local sign-in a
  stolen non-administrator token can now go local link, session, first passkey, step-up, new
  personal token. This is accepted, because local mode runs on loopback and the enrolled passkey
  is already a lasting credential.
- **The task-token list (`TaskTokenService.list_live`, `GET /api/v1/task-tokens`).** Administrator
  only (`authorize_admin_only(MANAGE_TOKEN)`): listing them is administering tokens, and a task or
  CI token is refused. Live tokens only (not revoked, not expired), newest first by
  `(issued_at, id)`. It holds no secret: `TaskTokenOut` has no `secret_hash` and no token value
  (`test_get_task_tokens_never_holds_a_secret`). An `environment` no token names gives `[]`, not
  404: the column is free text and an administrator learns nothing new from it. Names and the run,
  job and asset of a bound token are read for the page in one statement.
- **Revoking a task token from a browser.** `DELETE /api/v1/task-tokens/{key_id}` left
  `TOKEN_ONLY_ROUTES` (R4; not in the spec's list, found while building it): the spec has
  administrators revoke task tokens in Access, Tokens, which a cookie could not do there. Revoking
  puts no token in the browser, the reason the set exists, and takes no step-up (it removes
  access). `TaskTokenService.revoke` keeps its rules unchanged: an administrator revokes any;
  anyone else only a token minted for themselves over REST, with one refusal and one audit row
  for another's, a bound token or an unknown key id
  (`test_a_non_administrators_session_cannot_revoke_anothers_task_token`). `POST` stays
  token-only.
- **The configuration (`GET /api/v1/settings/configuration`, `describe_settings`).** Read-only, the
  server process's own settings, one entry per leaf in the order of `Settings`. Administrator only
  (`require_principal_admin`, the ADMIN role with a personal credential, the rule of the sign-in
  settings' PATCH): a task or CI token is 403, and reading records nothing. A secret never carries a
  value: `value` is `null` and `has_value` says set or not set. A setting is a secret when its
  annotation contains `SecretStr`, or its name is in `PLAIN_SECRETS`; `database.url` stays `str`
  (core's `DatabaseConfig`, read as text by every engine factory, already redacted in `repr`) and is
  in `PLAIN_SECRETS` instead of becoming `SecretStr` (R6). `source` is `set` when every step of the
  path is in `model_fields_set` (environment and `.env` alike, also a value equal to its default).
  Pins: `test_no_secret_value_reaches_the_answer` (sentinels in the master key, the bootstrap
  secret, the database password, the index URL and the HTTPS proxy; none in `response.text` or
  the log) and the guard
  `test_every_secret_looking_setting_is_masked_or_reviewed` (a new setting whose name looks like a
  credential fails until it is a `SecretStr` or goes in `REVIEWED_NOT_SECRET` with its reason).
- **One's own grants (`GrantService.held_grants`, `GET /api/v1/principals/{name}/grants`).** The
  rule of `explain` (R8): asking about oneself (`principal_name == p.name`, no task or CI scope)
  needs no right at all; anyone else, and a task or CI token even about its own principal, goes
  through `authorize_admin_only(MANAGE_GRANT)` before any lookup, so the 403 has one text for a
  principal that exists and one that does not (`test_someone_elses_grants_are_403_whether_or_not_they_exist`);
  an administrator gets 404 for an unknown name. The rows are the principal's unrevoked grants and
  those of every group it belongs to now, in one statement. The answer is `HeldGrantOut`, not
  `GrantOut`: it leaves out `granted_by` and `principal_id`, the ids of other people, so the route
  tells a person nothing about anyone else (`test_get_own_grants_has_no_other_persons_id` pins the
  exact keys). The group appears by name only.
- **The interface's writes to access (M7 parts 7 and 8, PR 3).** Groups, a group's members and
  grants are written from Settings › Access only by an administrator, as the server enforces
  (`authorize_admin_only`); the places follow `whoami.admin` and hide what would answer 403. Every
  write the server guards with step-up (grant create and revoke, group delete, member add and
  remove) asks for the passkey touch before the request (`guarded` in
  `ui/src/api/stepUpFirst.ts`: it reads the session's `step_up_until` and runs the ceremony when
  the touch is missing or ends within a minute); a cancelled touch sends nothing, and the 403
  `step_up_required` retry stays as the fallback. The interface never sends `override_managed` or
  `override_reason` (`e2e/access.spec.ts` checks every request): a scope an access file manages is
  read-only there, marked "⌂ Git", and shows the CLI command for an emergency. The refusal of a
  change that would leave no active administrator names the next step (`LAST_ADMIN_MESSAGE`).

- **Tokens and secrets in the interface (M7 parts 7 and 8, PR 4).**
  - **A new token is shown once and kept nowhere.** One's own token (`/account`, API tokens) is
    created with `guarded`, so the passkey touch comes before the POST. The answer's `token`
    lives only in the state of the dialog that shows it (`OwnTokensPanel`'s `CreateTokenDialog`,
    `ShownOnce` with `value`), never in storage, the address, a log or another text; Done and
    Escape unmount the dialog and the token with it. The `lakana login --url ORIGIN` line never
    holds it. Pins: `OwnTokensPanel.test.tsx` (`shows the token once, never again`),
    `e2e/tokens-secrets.spec.ts` (`own token by keyboard`, the page and both storages after
    Done). The interface issues no token for another principal; a service account's token stays
    with `lakana token issue`. Revoking a personal or task token needs no touch (it removes
    access); a personal revoke's confirmation says the task tokens it minted stop too (#719).
  - **A secret's value lives only in its field.** Add secret and Rotate never keep a value in
    React state: each is an uncontrolled `type="password"` input (`SecretValuesFields`'s
    `ValueField`), read from the field (`useValueInputs().read`) only when the form sends, since
    React copies a controlled input's value into its `value` attribute, a password field's too,
    where `outerHTML`, a DOM snapshot or a CSS attribute selector would reach it. The inputs have
    no reveal and no `name`, and `autoComplete="new-password"` (browsers ignore `off` on a
    password field; the Connections form does the same), so no saved password is filled in, with
    `data-1p-ignore` and `data-lpignore`, which ask password managers to ignore the fields.
    Chrome and Firefox may still offer to save a typed value once the form is sent; the person
    can decline. The values go in one request's body (`createSecret`,
    `rotateSecret`, with `guarded`), never in the address, storage, a log, an error, an
    attribute, a `title` or an `aria-*` text. A refusal keeps them as typed (the fields stay
    mounted), closing the dialog drops them with the fields. Pins:
    `SecretDialogs.test.tsx` (`a value never leaves its form`: the page's `outerHTML` as it is,
    every attribute, the text, the address, both storages and every console call, after a 422,
    after a 201 and after Cancel),
    `api/secrets.test.ts` (`sends the values only in the body`) and
    `e2e/tokens-secrets.spec.ts` (requests, console and storage).
  - **`whoami.secret_environments` names only the caller's own rights.** The live environments
    where `permits(MANAGE_SECRET)` holds for this credential (`GrantService.secret_environments`,
    one `permits_each` batch, recording nothing; a task or CI token gets `[]`). Settings offers
    Secrets and exactly those environments from it, so the UI hides only what would answer 403;
    the server still checks every secrets route. A linked environment outside the list reads
    nothing. Pins: `test_whoami_flags.py`, `test_ci_oidc.py`, `SecretsPage.test.tsx`.
- **Status and Repositories in the interface (M7 parts 7 and 8, PR 6a).**
  - **`whoami.reads_environments` and `whoami.instance_actions` describe only the caller.** The
    first is whether `permits(READ_ENVIRONMENT)` holds on the instance or on a live environment
    (`GrantService.reads_some_environment`), `RepositoryService._authorize_read` without its
    `MANAGE_REPOSITORY` shortcut; the second the `Action` values `permits` allows
    on the instance (`GrantService.instance_actions`). Both are one `permits_each` batch and
    record nothing; a task or CI token gets the scope its credential has (no instance action).
    Settings lists Repositories and offers Connect, Edit, Delete, Test access and the key
    changes from them; every repository route still checks its own right. Pins:
    `test_whoami_flags.py`, `test_admin_only_call_sites.py` (`_EXEMPT`).
  - **Host keys are trusted only by ticking fetched keys.** Edit never offers a text field for
    `ssh_known_hosts`: **Fetch host keys again** runs a worker's `host_keys` check and only the
    ticked lines are sent, as in Connect. `RepositoryOut.host_keys` lists every key ssh reads
    from the text, once, with its type as OpenSSH names it, its fingerprint as `ssh-keygen -l`
    prints it and its marker (`@cert-authority`, which trusts every host certificate it
    signed, or `@revoked`, which ssh refuses), so the browser hashes nothing; the page lists
    revoked keys apart and never as trusted. `known_host_keys` reads each line as OpenSSH 10
    does and skips what it skips: an unknown marker, base64 it cannot decode (unpadded, or a
    bit set past the last byte), a type word that names another type than the key, and a key
    it refuses (`ssh_keys.read_key`: the full wire format of each type, every length checked,
    no byte left over; an RSA modulus under 1,024 bits; an ECDSA point that is compressed, off
    the curve or that `sshkey_ec_validate_public` refuses; a certificate whose fields are
    malformed or whose authority's signature does not verify). `rsa-sha2-256` and
    `rsa-sha2-512` (and their certificate words) name an `ssh-rsa` key, listed once as
    `ssh-rsa`. A certificate's fingerprint is its certified key's, so a `@revoked` certificate
    revokes that key on the page as in ssh. Where the list differs from what ssh reads, it never
    shows as trusted a key ssh refuses: a certificate on a line without a marker is left out,
    since ssh never trusts a host through it (`sshkey_equal` compares types), so "No host key
    is trusted yet" shows when it is the only line; a certificate on a `@revoked` line is
    listed without its signature checked, so a revocation ssh applies always shows, even one
    signed by a security key (`sk-`) or by an RSA key `cryptography` refuses (an exponent under
    3 or even), whose signatures Lakana cannot check, and a revocation with a bad signature,
    which ssh skips, is shown too (it can only make ssh stricter); a certificate on a
    `@cert-authority` line is listed only when its signature verifies, so one signed by those
    keys is left out; and `ssh-dss` is skipped, which OpenSSH 10 no longer reads either. The
    reference is portable OpenSSH (8.9 to 10.2, OpenSSL). Apple's build (LibreSSL), which a
    worker on macOS runs, differs on two crafted keys only: it trusts an ECDSA point that
    `sshkey_ec_validate_public` refuses (left out here), and it skips a revocation signed by an
    RSA key with exponent 1 (listed here). A
    character base64 has no place for (non-ASCII, or a no-break space before a comment) skips
    the line, never fails the answer. Each distinct line is read once. The audit log's
    fingerprints (`known_hosts_fingerprints`) read the same lines but count every base64 key,
    hashed as written. Pins: `RepositoryDialogs.test.tsx` (`host keys are fetched and
    ticked, never typed`), `test_repositories.py` (`a line with a non-ASCII character still
    lists`), `test_known_host_keys.py` (each case also
    against `ssh-keygen -l -F` when it is installed), with keys ssh-keygen made
    (`packages/lakana-core/tests/host_keys/make.sh`).
  - **A replaced deploy key's private half never leaves the server.** Replace key and Make the
    missing keys call `POST /api/v1/repositories/{name}/deploy-key` through `guarded` (step-up
    before the call), and the answer carries only public keys and fingerprints. Delete asks for
    no touch (`NO_STEP_UP`), as the server.
  - **Status draws only what `GET /api/v1/status` answers the caller.** The detail (workers,
    compute, memory) comes only with `MANAGE_ENVIRONMENT` on the instance, and the scheduler is
    read only while it does; the interface decides nothing from the person's role.
- **Environments in the interface (M7 parts 7 and 8, PR 6b).**
  - **`whoami.managed_environments` describes only the caller.** The environments, live or
    deleted with their row still kept, where `permits(MANAGE_ENVIRONMENT)` holds
    (`GrantService.managed_environments`), in one `permits_each` batch that records nothing; a task
    or CI token names none. The interface offers usage, retention, delete and the deleted
    environments' actions from it (and from `MANAGE_ENVIRONMENT` on the instance, which covers
    every environment); every route still checks its own right. Pins: `test_whoami_flags.py`,
    `test_admin_only_call_sites.py` (`_EXEMPT`).
  - **Storage option values are written, never shown or kept.** An option can hold an inline
    credential (`_check_storage_options`). `GET /api/v1/environments/{name}/storage`
    (`CatalogService.environment_storage`, `MANAGE_ENVIRONMENT` on the instance, as changing the
    storage) answers the root, the secret's name and the option keys only; a test plants a value
    and looks for it in the answer and the log (`test_storage_names_the_option_keys_never_a_value`).
    In Create environment and Change storage a value is typed into an uncontrolled password field
    (`autoComplete="new-password"`, `data-1p-ignore`, `data-lpignore`) and read from it only when
    the form sends (`SecretValuesFields`): never React state, the address, a storage, a log, an
    error or an accessible name. Pins: `CreateEnvironment.test.tsx` and `ChangeStorage.test.tsx`
    (`an option's value never leaves its form`), `e2e/environments.spec.ts` (`an option goes
    nowhere`).
  - **The irreversible writes ask for the passkey first.** Create, protect and unprotect, change
    storage, a purging delete (`?purge=true`, also Delete the files of a deleted environment) and
    purge rows go through `guarded`, as `STEP_UP_ROUTES` lists them; a delete that keeps the
    files, restore, retention and the leftover clean-up ask for none (`NO_STEP_UP`). Remove from
    the catalog is offered only for a root no release could reach (the server's 409 stays the
    authority).
- **Sign-in and Configuration in the interface (M7 parts 7 and 8, PR 7).**
  - **The sign-in writes ask for the passkey first.** Saving the session lengths (`PATCH
    /api/v1/settings/sign-in`), creating an invite (`POST /api/v1/invites`) and issuing a recovery
    link (`POST /api/v1/principals/{name}/recovery-link`) go through `guarded`
    (`ui/src/api/signInAdmin.ts`), as `STEP_UP_ROUTES` lists them; a cancelled touch sends nothing.
    Withdrawing an invite or a link asks for none (`NO_STEP_UP`: it removes access). A new link is
    still shown once (`ShownOnce`) and lives only in that dialog's state. Pins:
    `signInAdmin.test.ts`, `SignInSettings.test.tsx`, `InvitesPage.test.tsx`,
    `RecoveryLinksPage.test.tsx`, `e2e/sign-in-configuration.spec.ts` (`Sign-in by keyboard`) and
    `e2e-server/sign-in-configuration.spec.ts` (`an aged touch is asked for before Save`).
  - **Configuration renders a secret from `has_value` alone.** `settingValueText`
    (`ui/src/settings/configurationRows.ts`) never reads a secret's `value`, so even a server that
    sent one would show nothing of it; the URL secrets (the database, the index, both proxies) stay
    fully masked as "secret, set" or "secret, not set", with no host (maintainer decision,
    2026-11-18). The answer lives in the page's component state only: never polled, never in a
    storage. Paths and hosts that are not secret are shown to administrators, as `lakana
    configuration` shows them; hiding them in the page alone would hide nothing the API does not
    answer. Pins: `configurationRows.test.ts` (`never reads a secret's value`: a value that throws
    when read), `ConfigurationPage.test.tsx` (a planted `mk-sentinel` in no text, attribute,
    storage or console call), `e2e/sign-in-configuration.spec.ts` (the same in a browser) and
    `e2e-server/sign-in-configuration.spec.ts` (the real bootstrap secret and master key in neither
    the answer nor the page).

## Token expiry and the token policy (#517, #393)

Core: `lakana_core.identity.token_policy`, applied in `PatService.issue`; settings through
`SessionService.set_limits` (`PATCH /api/v1/settings/sign-in`).

- **Every PAT `PatService.issue` makes is judged by `token_expiry`, in core.** No expiry asked
  for: `DEFAULT_TOKEN_DAYS` (90) or the owner's kind's shorter maximum. An expiry past the
  maximum (`person_max_days` for a `USER`, `service_account_max_days` for a `SERVICE_ACCOUNT`,
  each 1 to 365, default 90) is `ValidationError` naming the limit; `no_expiry` is refused unless
  `allow_no_expiry` (off by default), and with it an expiry is refused too. The REST route, the
  CLI, the web interface and `lakana login` (`cli_grants`, which passes `now=` and no expiry, so it
  follows the default and a shorter maximum) all reach that one check; never add a path that
  inserts a `PersonalAccessToken` row without it. Only `bootstrap=True`
  (`lakana_core.bootstrap`, the operator's token) skips it and stores no expiry.
- **The audit.** `PAT_ISSUED` records `expires_at` (ISO or `null`) and, for an allowed token
  without expiry, `no_expiry: true` (a shown field, `lakana_core.audit.content`). A policy change
  is `SIGN_IN_SETTINGS_CHANGED` with `person_token_max_days`, `service_account_token_max_days` and
  `allow_no_expiry` in `before` and `after`, in the same transaction, ADMIN role and step-up as the
  session lengths. A stored value is read strictly (`_whole_number`: JSON `true` is never a number
  of days), and anything unreadable falls back to the default, which is the strict side.
- **Widening the policy needs a browser session and a fresh passkey touch** (maintainer decision,
  2026-11-30). `SessionService.set_limits` refuses a change that `token_policy.widens` (either
  maximum grows, or `allow_no_expiry` turns on) when `p.session is None`, whoever the
  administrator: `PermissionDenied(WIDEN_FROM_BROWSER)`, which names Settings → Sign-in, audited
  unconditionally as `AUTHORIZATION_DENIED` (`operation: widen_token_policy`, `reason:
  not_from_a_browser`). A session goes through `require_step_up` as for the session lengths. Why:
  the general rule lets a token skip step-up, but a token itself must never be what widens the
  policy: every widening comes from a browser session with a passkey touch, and is audited.
  **Residual:** a stolen administrator's token still skips step-up for an invite
  (`links.issue_invite`), so it can invite a new person, grant them `ADMIN`, and let them register
  a first passkey and widen with a fresh touch; on `--local`, a local link minted from the token
  lets an administrator without a passkey register one. That attacker already holds lasting
  access through the new passkey, and each step is audited (threat model, "Credential theft").
  Narrowing (a shorter maximum, turning
  `allow_no_expiry` off) stays open to a token, so `lakana sign-in settings` offers only those
  (`--token-max-days`, `--service-account-token-max-days`, `--no-tokens-without-expiry`). Pins:
  `test_token_policy.py` (`test_a_token_cannot_widen_the_policy`, `test_a_token_may_narrow_the_policy`,
  `test_a_browser_widens_only_after_a_fresh_touch`), `test_token_expiry.py`
  (`test_a_token_only_narrows_the_policy`, `test_a_stale_touch_or_a_non_administrator_changes_nothing`).
- **Expiry is checked in three places, with one boundary.** A PAT is refused from its `expires_at`
  on (`expires_at <= now`) by `PatService.verify` (REST and the Iceberg REST catalog, through
  `deps.get_principal`), by `sessions._pat_valid` (a session a local link started from the token,
  `source_pat_id`, ended as `token_revoked`) and by `task_tokens._minting_pat_works` (a task
  token minted with it). A change to the condition in one of them goes into the other two in the
  same change. There is no PostgreSQL-wire endpoint. `token_expiry` also refuses an expiry that
  is not in the future, and judges a number of days (`expires_in_days`, the REST and CLI form)
  against the maximum before working out a date, so any number past it gets the message that
  names the limit. An expired token's 401 (`EXPIRED_MESSAGE`) names the
  date and the next step; it is raised only after the secret verified, so it tells nothing to
  someone without the token. Pins: `test_token_policy.py` (core), `test_token_expiry.py` (server:
  the 401 on `/api/v1/whoami` and `/v1/dev/namespaces`).
- **Old tokens are not cut off.** A PAT issued before the policy keeps `expires_at` `NULL` and
  works until revoked (maintainer decision, 2026-11-29); `exceeds_policy` (`ListedPat`, every
  token list) marks it, and any live token whose lifetime from `created_at` passes today's
  maximum, so an administrator can find and replace them. Never the bootstrap token, a revoked
  or an expired one. **Residual:** such a token is as strong as before until it is replaced.
- **The notice reads only one's own rows.** `PatService.expiring` lists the caller's own live
  tokens ending within `EXPIRY_NOTICE` (7 days) for `whoami.expiring_tokens`; a task or CI token
  gets `[]`. It is the same for a session and a token of the person, so `test_session_parity.py`
  holds.

## Governed table creation and append (M4a)

- **The append path runs in the API process and executes no SQL.**
  `POST /api/v1/environments/{env}/namespaces/{path}/tables/{name}/data`
  (`lakana_server.api.platform.tables.append_table_data`) decodes an Arrow IPC
  stream and calls `CatalogService.append` directly, and
  `PUT …/data` (`replace_table_data`, M5a) calls `CatalogService.replace`
  the same way — neither ever enqueues a
  query or reaches a worker, so "query execution runs only in workers"
  still holds; this route's write is a catalog/storage operation, not a SQL
  one.
- **Both Arrow write routes share `_governed_arrow_write`** (M5a), so every
  control below — the pre-check, the concurrency cap, the byte/array caps,
  the compression and type refusals and full validation — applies to a
  replace exactly as to an append. A repeatable `source` query parameter
  declares the tables the rows came from; each must exist and be READ-able
  by the caller before anything is written, and each gets a lineage edge. At most
  `MAX_SOURCE_VERSIONS` (64) `source` values and none longer than a legal dotted name
  (`check_sources`, called by both routes before the body is read and again by
  `resolve_lineage_sources`); a name a message must quote is cut by `identifiers.shown`
  (200 ASCII characters), the one helper the artifact messages use too.
- **Authorization runs before the body is read at all, not just before the
  write.** `CatalogService.check_can_append`
  (authorize `Action.WRITE_TABLE`, resolve the table, refuse a
  non-`ICEBERG`/external table) runs first, via `run_in_threadpool`, before
  `request.stream()` is ever touched — an unauthorized or nonexistent-table
  request is refused without spending any time or memory on a body that
  was never going to be written. `CatalogService.append` re-authorizes and
  re-resolves the table itself immediately before the actual write, since
  grants or table type could change between the two calls; `check_can_append`
  is an optimization, not a substitute for that.
  The replace route runs `check_can_replace` instead: `WRITE_TABLE` first in every
  case, so a caller without it learns nothing about whether the table exists, and
  `CREATE_TABLE` only when `expected_snapshot_id=none` names a missing table the upload
  would create (M5c2a).
  In a protected environment a `WRITE_TABLE` holder can get 409 for a numeric
  `expected_snapshot_id` on a missing table before the lockdown guard runs; that reveals
  nothing a `WRITE_TABLE` holder could not already see, and nothing to anyone without it.
- **The pre-check's database connection is released before the body is
  read, and the route caps both concurrency and read time.** `check_can_append` runs a `SELECT`, and holding its pooled
  connection open for the rest of the client-paced `request.stream()` read
  was reproduced exhausting the default connection pool with 16 stalled
  uploads, freezing an unrelated request for the pool-checkout timeout.
  `append_table_data` injects the same request-scoped `Session` `catalog`
  uses (FastAPI caches a `Depends` result per request, so it is the same
  instance) and calls `session.rollback()` immediately after the
  pre-check, via `run_in_threadpool` — `append` re-authorizes and
  re-resolves the table itself regardless, so releasing the connection
  here costs nothing. The request's place goes back too while the body arrives (`without_a_place`). Two further, independent bounds close the rest of
  the resource-exhaustion surface: `app.state.append_concurrency_limiter`
  (`lakana_server.concurrency.fair_slots`, at most half of them for one account,
  `Settings.append.max_concurrent`, `LAKANA_APPEND__MAX_CONCURRENT`) refuses
  a request outright (503, `Retry-After: 1`) rather than queuing it once
  that many appends are already in flight in this process, and the whole
  body read is wrapped in `asyncio.timeout(Settings.append.
  read_timeout_seconds)` (`LAKANA_APPEND__READ_TIMEOUT_SECONDS`), refusing
  (408) a client that stops sending mid-upload rather than holding its
  slot and connection indefinitely.
- **The wire body is bounded by a byte cap, but a byte cap on wire size
  alone does not bound memory.** The route
  reads `request.stream()` incrementally into a running total and raises
  `lakana_server.errors.PayloadTooLargeError` (413) the moment that total
  exceeds `Settings.append.max_bytes` (`lakana_server.settings.AppendConfig`,
  `Field(gt=0)`, default 268 435 456), read from `LAKANA_APPEND__MAX_BYTES`
  — this bounds a request with no `Content-Length` header exactly the same
  as one with it. But Arrow IPC body compression breaks the assumption
  that wire size and decoded size are comparable: a 2,288-byte `zstd`
  stream was reproduced decoding to 64 MB, a ~28,000:1 ratio, because
  `pyarrow.ipc.RecordBatchStreamReader` allocates each buffer at its
  *declared uncompressed* length before decompressing into it — a small
  request can force a large allocation regardless of how tight the wire
  cap is set. `lakana_server.api.platform.tables._decode_arrow_stream`
  scans every IPC message's metadata for a declared compression codec
  (`_message_declares_compression`, a hand-rolled FlatBuffers field read —
  there is no public pyarrow API for this) *before* decoding any batch,
  and refuses outright (422, "compressed Arrow IPC is not supported; send
  uncompressed") rather than trying to decode-then-check, since the
  oversized allocation would already have happened by then. Only once
  every message is confirmed uncompressed does the decoded-size cap below
  mean anything: with compression ruled out, a batch's `.nbytes` is bounded
  by the same wire-byte cap already enforced above (uncompressed wire size
  and decoded size are the same order of magnitude), and the running total
  is checked again there purely as an independent, cheap second bound —
  not because decoded size could otherwise run away unbounded.
- **The byte cap, the compression refusal, the schema's own column count,
  and cumulative batches × columns are what bound memory together — not
  the byte cap alone.** `_decode_arrow_stream`
  refuses a schema declaring more than 1000 columns outright (422),
  matching `TableCreate`'s own bound, before any batch is decoded; and
  once every message is confirmed uncompressed, each decoded batch's
  `num_columns` counts toward `Settings.append.max_arrays`
  (`LAKANA_APPEND__MAX_ARRAYS`, `Field(gt=0)`, default 100 000), refused
  (413, suggesting fewer/larger batches) as soon as the cumulative total
  is exceeded, without decoding the rest of the stream. This exists
  because each decoded batch costs roughly 1–3 KB of object overhead in
  decode and again in pyiceberg, independent of its byte size: 1.7M
  one-row batches inside a 256 MiB body — safely under the byte cap — was
  reproduced costing +1.46 GB RSS and 7s to decode, then +3.3 GB and 32s
  in the pyiceberg append. The decoded table is then `combine_chunks()`d
  before being handed to `CatalogService.append`, for the same reason on
  the receiving side. **Residual, by design:** per-array overhead up to
  whatever `max_arrays` is configured to allow — the cap bounds it, it
  does not eliminate it.
- **A field's Arrow type is checked against a fixed allowlist before any
  batch is decoded.** Not every type a
  compression bomb-free, cap-respecting stream can declare is safe to
  validate or hold in memory: `string_view`/`binary_view` arrays can pack
  many short views that each reference the *same* large shared data
  buffer, so `Table.validate(full=True)`'s UTF-8 check ends up
  re-validating that buffer's content once per view — a request safely
  inside the byte cap was reproduced describing views whose combined
  *logical* content reached several gibibytes, all backed by a
  single-digit-megabyte wire body. `_decode_arrow_stream` checks every
  field in `reader.schema` — available immediately once the stream is
  opened, before any batch is read — against `_is_allowed_arrow_type`: an
  explicit allowlist (`int32`, `int64`, `float32`, `float64`, `bool`,
  `string`, `large_string`, `binary`, `large_binary`, `decimal128(p,s)`,
  `date32`, `time64("us")`, `timestamp("us")` with or without a timezone,
  `uuid` — the last added after the allowlist was found
  refusing a caller's legitimate `uuid` column, which every other layer of
  the append path already accepted)
  mirroring the Arrow types `lakana_core.catalog.append`'s own schema check
  can ever accept — `lakana-server` cannot import pyiceberg
  (`server-goes-through-core`), so this list is a hand-maintained, no-import
  mirror rather than something derived from core directly, and a comment
  at its definition says so. A field outside the allowlist (`dictionary`,
  `list`, `struct`, `string_view`, ...) is refused (422, naming the field)
  before a single batch is decoded or validated — types `to_iceberg_schema`
  could never produce from a caller's JSON column list anyway, so this
  costs a legitimate caller nothing.
- **A batch is fully validated before anything else reads it — including
  its own `.nbytes`.** Calling `.nbytes` on
  a batch whose internal lengths are corrupted but not yet validated was
  reproduced *segfaulting the process outright* — not raising a Python
  exception, a crash no `except` clause anywhere can catch. The
  reproduction used a dictionary-encoded column whose dictionary batch
  declared an internal length far larger than its actual buffer
  (`pyarrow.lib.ArrowInvalid: Buffer #1 too small ... length 2231369730`)
  — a call to `batch.validate(full=True)` on that exact batch raises this
  error cleanly, but the very next line reading `batch.nbytes` on the same
  unvalidated batch segfaults. `_decode_arrow_stream`'s per-batch loop
  therefore calls `batch.validate(full=True)` *before* `batch.nbytes` or
  anything else touches the batch, every time, with no exception —
  defense in depth alongside the type allowlist above, which already
  refuses the dictionary type this specific reproduction used, but the
  ordering itself is the actual fix for the general class of bug (an
  unvalidated batch's derived properties are not safe to read, regardless
  of which type triggered a given corruption).
- **Malformed-but-decodable data is caught by full validation, not left
  for a later crash.** After decoding,
  `_decode_arrow_stream` calls `data.validate(full=True)` once more on the
  assembled table (each batch was already validated individually, per the
  point above). Corrupted offsets in a string/binary array (non-monotonic,
  or an out-of-bounds final offset) can decode "successfully" under
  pyarrow's lighter default validation and only fail unpredictably the
  first time something downstream touches the bad bytes — reproduced as a
  bare `SystemError` from `.cast()` on such an array. The decode step's
  exception handling catches `pyarrow.lib.ArrowException` (covering
  `ArrowInvalid`, `ArrowNotImplementedError`, `ArrowMemoryError`,
  `ArrowTypeError`), `OSError`, and bare `ValueError` — the last needed
  because `Table.validate(full=True)` itself was observed raising a bare
  `UnicodeDecodeError` (a `ValueError` subclass, not a pyarrow exception)
  on a corrupted string array — so every decode failure this function can
  produce surfaces as its own `ValidationError` (422), never an unhandled
  500.
- **Decoding runs off the event loop.**
  `_decode_arrow_stream` is synchronous and can be CPU-bound —
  `Table.validate(full=True)` scales with a batch's logical content, not
  its wire size. `append_table_data` calls it via `run_in_threadpool`
  (alongside the two `CatalogService` calls, already threadpooled since
  the first hardening), never inline on the `async def` route, so a slow
  decode/validate never blocks the event loop other requests share.
- **Arrow field and schema metadata is stripped before that validation
  runs, so a stale or mismatched `PARQUET:field_id` can never redirect a
  write.** pyiceberg's writer honours a
  `PARQUET:field_id` metadata entry on an Arrow field when present, writing
  that column by its declared id rather than by name — even though the
  schema check right after (below) validates column identity purely by
  name. Caller-supplied metadata with a stale or mismatched `field_id` was
  reproduced committing swapped columns (`a=99, b=1`) despite passing that
  by-name check, and a field id pointing at a column of a different
  Iceberg type raising an unhandled exception (500) from deep inside
  pyiceberg's own schema-compatibility check. `lakana_core.catalog.append.
  strip_field_metadata` rebuilds the schema with every field's metadata
  removed (`Table.from_arrays`, not `Table.cast` — casting to a
  non-nullable target whose actual column contains a null raises its own
  bare `ValueError`, exactly the "null in a required column" input the
  schema check below exists to catch cleanly) and the table's own schema
  metadata cleared, leaving pyiceberg nothing to key off but the same
  column order/name the schema check already uses.
- **Schema validation happens before any file is written.**
  `CatalogService.append` checks the decoded Arrow schema column-by-column
  against the table's current Iceberg schema before any data file is
  written — an extra, missing, mismatched-type, or wrongly-nullable column
  is refused by name.
- **Writing outside the table's own location is closed by the same
  controls as every other write.** Data files are written under the
  table's id-suffixed, Lakana-assigned location and committed through the
  existing `commit_table` compare-and-swap; a file written for a commit
  that then loses the race is deleted best-effort. See "Row filters and
  column masks" above and `docs/security/threat-model.md`'s "Reading
  tables one is not granted" row for the location-confinement mechanism
  this reuses.
- **Every successful append is audited.** `AuditEventType.TABLE_APPENDED`
  is recorded in the same transaction as the commit, with detail
  `{rows, files, snapshot_id}` — never the appended values themselves.
- **Table creation from a JSON schema goes through the same `create_table`
  every other path uses.** `POST /api/v1/environments/{env}/namespaces/{path}/tables`
  converts the caller's `[{"name", "type", "nullable"}]` list to an Iceberg
  `Schema` (`lakana_core.catalog.json_schema.to_iceberg_schema`) and calls
  `CatalogService.create_table` — the medallion-namespace rule and the
  refusal of a caller-supplied `location` both still apply, unchanged.
  `TableCreate`'s own schema bounds a column name
  to 255 characters, a type name to 64, and the column list to 1000
  entries, and sets `model_config = {"extra": "forbid"}` so a caller-sent
  `"location"` (or any other unrecognised field) is refused with a 422
  rather than silently ignored. `ColumnIn` sets
  the same `extra="forbid"` at the per-column level.

## The SDK's own credentials and surface (M4a)

- **The SDK speaks only to the platform API.** `lakana` never imports `lakana-core` or
  `lakana-server` (`import-linter`'s `sdk-is-independent` contract) and holds no storage or
  database credential of its own — every operation, including `tables.append`, is an HTTP
  call to a route in `lakana._routes.ROUTES`, authenticated with the caller's own PAT or task
  token. It has no privileged path around the REST API, the same as the CLI or any other
  caller (see "The REST API is the only way in" above).
- **Tokens are never logged or shown in a `repr`.** `lakana._tokens.mask_token` masks
  everything but a token's key-id prefix (e.g. `lakana_pat_<key>_***`); `Client.__repr__` and
  `ResolvedConfig.__repr__` both use it, and an HTTP-mapped error's message comes only from
  the server's own response body, never from the request that carried the token.
- **Credentials at rest: the profile file must be `0600` or stricter.**
  `lakana._config._read_profile_file` opens `$XDG_CONFIG_HOME/lakana/config.toml` (or
  `~/.config/lakana/config.toml`) once, with `O_NOFOLLOW`, and checks its permission mode on
  that same file descriptor before reading — no window between the check and the read for
  the file to be swapped for a symlink (TOCTOU). A mode with any group/other bit set is
  refused with `ConfigError` naming the `chmod` to run; a symlinked file is refused outright
  via the `O_NOFOLLOW`-triggered `ELOOP`. Once parsed, `lakana._config.validate_profile_document`
  (shared by the SDK's reader and the CLI's writer) refuses a file of the wrong shape — a
  non-table `profiles`, or a non-string `url`/`token`/`default_environment`/`default_profile`
  — with `ConfigError` naming the key, instead of crashing. **Known limitation:** this guards the file itself,
  not its parent directory — a symlinked *parent* directory is not detected, matching the
  documented gap in `docs/security/threat-model.md`'s "SDK credentials at rest" row. An OS
  keyring integration is a deliberate non-goal for now: a single, permission-checked file is
  the whole credential-storage model.
- **The CLI's profile writes** (`lakana.cli._profiles`, the only writer): atomic — a fresh
  temp file opened `O_CREAT|O_EXCL|O_NOFOLLOW` with mode 0600, fsynced, then `os.replace`d
  over the target, in a 0700 directory, which is then fsynced itself on POSIX so the rename
  survives a crash. An existing file the SDK would refuse (symlink,
  group/other permissions) is refused, never re-permissioned or rewritten; the parent
  directory gets the equivalent check on write — a symlinked `~/.config/lakana`, or one made
  readable/writable by group or other, is refused rather than written into (POSIX only;
  skipped on Windows, where neither check applies). TOML values are quoted with JSON's
  string escaping, plus one addition JSON doesn't require: DEL (`0x7F`), which TOML basic
  strings forbid unescaped, is escaped too.
  **Accepted TOCTOU window:** the parent directory is checked with `lstat` and the temp
  file is opened afterwards by path, so the directory could in principle be swapped for a
  symlink in between. Winning that race needs write access to the parent of
  `~/.config/lakana` (normally `~/.config`, i.e. the user's own home), which already means
  the user account is compromised; closing it (`openat` relative to a directory fd) isn't
  worth the portability cost.
- **No token on the command line.** The CLI has no `--token` option (it would reach shell
  history and `ps`); tokens come from a hidden prompt, `--token-stdin`, `LAKANA_TOKEN`, or
  the profile. A newly issued or minted token is printed once; every other output path —
  errors, `profile list`, `--verbose` tracebacks — carries at most the masked key id.
- **`--url` can't carry a profile's token to another origin.** When the token comes from the
  profile file (neither `LAKANA_URL` nor `LAKANA_TOKEN` is set), `lakana.cli._state.
  default_client_factory` accepts `--url` only if its origin — scheme, host, and effective
  port — equals the origin of the profile's own `url`; only the path may differ. Anything
  else is refused with `ConfigError` (exit 3) before a client is built, so a typo or a pasted
  `--url https://attacker…` never sends the stored token anywhere. When `LAKANA_URL`/
  `LAKANA_TOKEN` supply the credentials, `--url` may override the URL freely: the user handed
  over that token for this invocation.
- **The append path itself (`tables.append` on the SDK side) is documented in "Governed
  table creation and append (M4a)" above** — the SDK serializes the caller's
  `pyarrow.Table`/`RecordBatch` to an uncompressed Arrow IPC stream (`combine_chunks()`d,
  written as batches capped at 65,536 rows each, so a normal upload
  stays far below the server's `max_arrays` cap without the caller thinking about batching)
  and retries once on a `409 Conflict` (not when the caller passed `expected_snapshot_id`: the conflict is then the answer); every actual control (byte cap, compression check,
  type allowlist, batch validation, the array/column caps) lives server-side and is
  described there, not duplicated here. Three SDK-side data-shape adjustments, all in
  `lakana._arrow`: only a UTC-alias timezone (`UTC`, `+00:00`,
  `Etc/UTC`, `Z`, mirroring pyiceberg's own `UTC_ALIASES`) maps to `timestamptz` — any other
  timezone is refused locally, naming the column, rather than silently reinterpreted, since
  Iceberg's `timestamptz` always means UTC; and a `timestamp[ns]` column (pandas' default)
  is safely cast to `timestamp[us]`, refusing (naming the column) rather than truncating a
  column that actually holds sub-microsecond precision. `tables.append` also sends its own
  300s timeout, longer than `Client`'s general default — **a timeout on
  append is ambiguous, not a clean failure**: the server may have already committed by the
  time the client gives up waiting, so a caller that blindly retries a timed-out append can
  duplicate rows, unlike the `Conflict` retry above, which is safe precisely because a
  conflict response proves nothing committed from that request.

## Governed writes, views, lineage and maintenance (M5a)

- **Every write is authorized twice, at submission and in the worker.** `QueryService.submit_write`
  authorizes `SUBMIT_QUERY`, then `CREATE_TABLE` for `create` and a new view, `WRITE_TABLE` for
  `replace`, `append` and an existing view, and — for an incremental append — `READ_TABLE` on the
  target too, since the watermark is a value from the target's rows. Each action is checked before
  the target's existence is revealed. The worker re-authorizes through `CatalogService`
  (`write_batches`, `read_watermark`, `create_or_replace_view`), so a grant revoked while a run is
  queued fails the run unwritten. Reading every source still needs `READ_TABLE`, as for any query.
- **An incremental append is refused while a row filter or column mask on its target applies to
  the caller**: the watermark comes from Iceberg manifest statistics over every row, including rows
  the caller can't see.
- **A merge (`CatalogService.merge`, `POST …/tables/{name}/merge`) needs `READ_TABLE` as well as
  `WRITE_TABLE` (except for a bound task token on its own asset, see "A bound task token on its
  own asset is a non-reader"), and is refused while a row filter or column mask on its target applies to the
  caller** (`check_can_merge`, run as the route's precheck and again by `merge`). A merge reads
  the target's rows that the batch's keys match and compares them: `rows_updated` against
  `rows_inserted`, the "key repeats in N rows of the table" refusal and a no-op that commits
  nothing would each tell the caller about rows or values it may not see. A key of several
  columns is capped at `COMPOSITE_KEY_MAX_ROWS` (5,000) rows per batch, checked before anything
  is read: pyiceberg matches such a key with one filter term per row and its time grows with the
  square of the batch, so an uncapped batch would hold a server thread and an append slot for
  minutes. The matching rows are read up to `LAKANA_RUN__MAX_HISTORY_OPEN_BYTES`, counted batch by
  batch over all files (`_read_matching`); past it the merge is refused before anything is written.
- **A zero-row batch never writes a file.** An empty result creates or replaces the table without
  an empty Parquet file, and an append of nothing leaves no orphan.
- **Masked data is persisted masked.** A write's SELECT goes through the same rewriter as a query,
  so the target receives exactly the rows and values the caller may see. This is the intended,
  safe outcome, not a leak: a masked value is never written unmasked. (A `NULL` mask yields an
  integer-typed column in DuckDB, which can make a `replace` into an existing string column fail
  its schema check.)
- **Writes are atomic.** A write's data files go under the target's own id-suffixed location and
  are published by one commit through `commit_table`, so M3f's snapshot guards apply. `replace` is
  one `OVERWRITE` snapshot; `create` publishes the table row with its first snapshot in one step.
  On any failure every data file and manifest the write created is deleted; the only residue is a
  metadata JSON written before a lost compare-and-swap, as for any commit.
- **A write whose rows depend on its target commits only against the snapshot it read.** An
  incremental append is pinned to the target snapshot its watermark was read from, and a write
  whose query reads its own target — directly or through a view — to the snapshot resolution
  listed the target's files from (`SnapshotPin`, `write_batches(pin=…)`). If the target changed in
  between — another run, an Arrow append, a drop and re-create — the run fails with a
  `ConflictError`, "<table> changed during the write; retry.", commits nothing and deletes every
  file it wrote, instead of appending rows a second time or overwriting rows it never read. A
  write that loses the commit compare-and-swap fails with the same message. A plain append and a
  `replace` that doesn't read its target stay unpinned: their rows don't depend on the target, so
  landing after a concurrent append is a valid serial order, and concurrent plain appends still
  both land. A `create`'s target can't exist yet, so it has nothing to pin.
- **Views use invoker's rights and can't widen access.** `query_rewrite.expand_views` replaces
  every view reference with its stored SQL before resolution, so resolution and the policy rewrite
  see base tables only. A reader needs `READ_TABLE` on the view and on every table beneath it; a
  denied view is reported with the same opaque message as a denied table. A view's stored SQL is
  re-checked against the AST guard at expansion, and a view reference carrying a construct the
  expander can't carry over faithfully is refused rather than silently altered (only joins,
  pivots and samples carry over; a `LATERAL VIEW` is refused). A view's stored SQL may hold no
  placeholder either, as for submitted SQL. A query expands at
  most 100 view references, and a bounded amount of view SQL ("The work of one parse is bounded").
  `table show` shows a view's SQL and references only to a caller who can
  `READ_TABLE` every referenced table; otherwise it returns `hidden_references`, a count. The SQL
  also needs the content gate (#587, "Preview and Defined in"). A stale
  view's message names a renamed table only if the reader may read it; otherwise it is word for
  word the message for a dropped one ("was dropped or replaced"), so the two can't be told apart.
  Views are never exposed over
  Iceberg REST, including `DELETE`. A row filter or column mask can't be attached to a view
  (`ValidationError`): expansion replaces the view before policies resolve, so it would silently
  never apply. Attach it to the view's base tables, whose policies always apply.
- **Lineage is pruned by grants.** `LineageService` shows only nodes the caller may `READ_TABLE`
  (a dropped node is checked at the **namespace** its edges recorded, never as a table — see below), counts the rest in
  `hidden_nodes`, and never walks through a hidden node, so it can't reveal a hidden table's name
  or that two readable tables connect through one. A graph has at most 500 nodes, after which the
  response sets `truncated` — only when a node the caller may read is left out, so a hidden node
  past the cap is counted in `hidden_nodes` and never sets it.
- **A dropped table's lineage node is identified by its table id and shown only at namespace level
  or above.** A lineage node carries the table's id; the table row is gone once dropped, so
  the node can no longer be checked as that table. It is never checked under its recorded *name*
  as a table: a table recreated under that name has a different id, and a table-level `READ_TABLE`
  grant on it must not reveal the old node, its edges, snapshot ids or run ids. A dropped node is
  visible only to a principal holding `READ_TABLE` on the namespace of the **newest** name recorded
  for its id on any edge (`LineageService._newest_recorded_name`; a namespace grant there or above,
  which would have covered the table) and to administrators. One name per id, not the name on the
  edge the walk meets first, so the verdict and the name shown are the same from every root (#53);
  a legacy name with more dots (`bronze.x.y`) is split at the last one (namespace `bronze.x`).
  Never add a code path that authorizes a dropped node through a `Securable.table_scope`.
  **A principal acting with a task token never sees a dropped node** (any token with a task
  scope, bound or not): a token's asset patterns can name a namespace without saying which
  dropped table they meant, so the node is counted in `hidden_nodes` like any hidden one
  (`test_lineage_graph_task_token.py`, with the real `GrantAuthorization`).
  Residuals: a grant on the exact path of a namespace is revoked when the namespace is dropped
  (`drop_namespace`, in the same transaction), but a grant on an *ancestor* namespace or the
  environment covers a recreated namespace as it always did, and so shows the lineage of tables
  dropped from the old one; likewise an administrator who newly grants read on a recreated
  namespace also exposes it. A rename does not write an edge, so a table renamed and then dropped
  with no write after the rename is judged by its name before the rename. The pins are
  `test_lineage_visibility_integration.py` and `test_lineage_graph.py` (the moved-then-dropped
  tests).
- **Maintenance deletion is confined to the table's own location.** Orphan candidates are only
  files under `<location>/data/` and `<location>/metadata/` that the table owns under the "most
  specific owner" rule (a nested table's files are never its own), that no remaining snapshot,
  manifest list, manifest or metadata file references, that aren't `*.metadata.json`, and whose
  modification time is known and older than `older_than_hours` (default 72, minimum 1, maximum
  87600 — ten years — on every surface, settable per call; the cutoff is computed before the
  expiry commits, so a bad value can never leave an unaudited expiry). On `file://`, symlinks are
  never followed. Orphan removal is skipped while a write
  run into the table is running. Expiry commits through `commit_table` under `MAINTAIN_TABLE`,
  which only the built-in admin role carries and which is not a task-token action.
- **Maintenance fails closed.** Expiry commits only against the exact metadata it selected from;
  a concurrent change (a new snapshot, a branch or tag) makes the run select again from the new
  metadata and read the manifests it has not read. After `_EXPIRY_TRIES` tries it ends, with nothing
  expired and nothing deleted; the report sets the machine-readable `conflict: true` (note "table changed during maintenance,
  retry"), and the CLI exits 7 on `conflict`, never on the note's wording. The metadata pointer is
  re-read immediately before orphan deletion; if it moved, orphan removal is skipped with a note
  (the expiry stands; not a conflict). If any referenced path is not
  within the table location in canonical form (another writer's `s3a://` or `file:/` spelling,
  say), orphan removal is skipped with a note rather than guessed at.
- **A cutoff shorter than the longest external write is unsafe.** The running-write guard only
  sees Lakana's own write runs. A writer that reaches the table another way (Iceberg REST, an
  external engine) has its files unreferenced until it commits, and maintenance deletes
  anything older than the cutoff. Keep `older_than_hours` above the longest such write.
- **Residual, by design:** a dropped table's leftover files inside a namespace nested under another
  table's `data/` directory are indistinguishable from that table's orphans (the M3f "most specific
  owner" residual); maintenance would delete them.

## Webhook egress (M5d-c)

`lakana_worker.egress` is the only code that sends a webhook. Since #15 its address checks, pinning,
TLS and proxy set-up, deadline, log silencing and failure reasons live in `lakana_core.net.egress`,
which the CI OIDC fetcher shares ("CI OIDC verification" below); the webhook reasons, the
`LAKANA_WEBHOOK__*` allow-list and the test hook stay in the worker, and the worker's tests run
unchanged against it. A webhook URL is hostile input:
anyone with the deploy right can name a secret of the environment as one if it is unbound or bound
to the environment. `test_egress.py`
pins each line.

- **Check, then pin.** `check_destination` requires `https` and port 443, resolves the name
  once, checks **every** address and returns the one to connect to. `post` connects to that
  address (`https://<ip>:443/...`) with `Host` set to the name and `extensions["sni_hostname"]`
  set to the name, so the certificate is verified against the **name**, never the address, and
  DNS cannot answer differently between check and connect. A test fails the lookup after the
  check to prove no second resolution happens.
- **Refused:** everything the standard library does not call global, plus explicit lists:
  private, loopback, link-local (`169.254.0.0/16`, `fe80::/10`), `100.64.0.0/10`, `0.0.0.0/8`,
  documentation and benchmarking ranges, multicast, `240.0.0.0/4`, `fc00::/7`, `fec0::/10`
  (deprecated site-local, which `ipaddress` calls global on 3.11 and 3.14; #243), the unspecified
  address, and any IPv6 form that embeds such an IPv4 (mapped, compatible, 6to4, Teredo,
  NAT64: the well-known `64:ff9b::/96` and the local-use `64:ff9b:1::/48` of RFC 8215, both
  judged by their last 32 bits). All of 6to4 is refused. A shorthand IPv4 spelling (`127.1`, `2130706433`, a last label
  of digits) is refused before any lookup. Userinfo in the URL is refused.
- **No ambient configuration.** `httpx` runs with `trust_env=False` and `follow_redirects=False`;
  `HTTPS_PROXY`, `SSL_CERT_FILE` and the like change nothing. `LAKANA_WEBHOOK__PROXY` is the
  only proxy; with it the destination name is still checked but cannot be pinned (the proxy
  resolves it), so the proxy is trusted. `LAKANA_WEBHOOK__CA_BUNDLE` replaces trust and never
  disables verification. `LAKANA_WEBHOOK__ALLOW_HOSTS` exempts named hosts from the scheme and
  port rules and from the private-address check, nothing else: a listed host is still refused
  (`NEVER_REACHABLE`) when any of its addresses `is_never_reachable` (loopback, link-local,
  unspecified, multicast, reserved, `fd00:ec2::254`, `fd20:ce::254`, `100.100.100.200`,
  `192.0.0.192`, Azure's WireServer `168.63.129.16` (#543), or an IPv6 form that
  carries such an IPv4), the rule of `LAKANA_CI_OIDC__ALLOW_HOSTS` (#243). One exception: the
  entry `localhost`, for the URL host `localhost` only, may reach loopback addresses (never the
  rest of the set), so that a receiver on the worker's own machine still works (the get-told
  documentation example); any other listed name whose DNS points at loopback is refused. The
  scheme and port exemption stays: an internal chat server on `http` or another port is the
  setting's purpose, and with the address rule the exemption reaches no address the rule
  refuses. Pins: `test_an_allowed_host_never_reaches_loopback_link_local_or_metadata`,
  `test_a_listed_localhost_may_reach_loopback_and_nothing_else_never_reachable`.
  **Residual:** a NAT64 prefix length other than /96 inside the local-use `64:ff9b:1::/48`
  (RFC 6052 then places the IPv4 elsewhere) is not decoded, so a host on
  `LAKANA_WEBHOOK__ALLOW_HOSTS` or `LAKANA_CI_OIDC__ALLOW_HOSTS` that resolves to such an address
  carrying a metadata or loopback IPv4 is reached as a private address; an unlisted host is
  refused there, because the whole `/48` is not global. A NAT64 prefix an operator chose in their
  own global IPv6 space cannot be known at all: an address in it looks public, to listed and
  unlisted hosts alike, and only the NAT64 gateway's own rules keep it from internal IPv4
  destinations.
- **No URL in any text.** Every exception is reduced to a fixed reason
  (`lakana_core.net.egress.classify`); `str(exc)`
  of an `httpx` error embeds the URL and is never read. Refusals are raised outside `except`
  blocks, so no exception is chained to them. `Destination.__repr__` hides everything. One
  deadline covers the whole attempt (`asyncio.wait_for`), so a server that dribbles bytes cannot
  hold a worker.
- **The test hook.** `_TEST_ALLOW_LOOPBACK` admits loopback addresses (and a port other than
  443 on them). Only the `allow_loopback` fixture in the worker's `conftest.py` sets it, and
  `test_nothing_in_the_source_tree_sets_the_test_hook` greps every package's `src` to keep it so.
- **Lookups and addresses.** The name (and an operator proxy's name) is resolved on a module-level
  thread pool with `RESOLVE_TIMEOUT` (5 s), as an absolute name (`host.`), so no search domain is
  tried; a timeout gives a fixed, retryable reason. One attempt can take up to about 20 s in all
  (the webhook's lookup and the proxy's, each up to 5 s, then the 10 s request), inside the 60 s
  lease. Every address is checked, then each is tried
  in the system's order until one connects, within the attempt's one deadline. A certificate
  failure or a broken answer ends the attempt. Port 0 is refused.
- **httpx and httpcore never log during a send.** `httpx` logs the full URL (the secret) at INFO
  and `httpcore` traces host names at DEBUG, so a filter on every logger of both (children such
  as `httpcore.connection` included, re-attached at the start of each `post`) drops their records
  while a `ContextVar` flags a send in progress. Outside a send their logging is untouched.
  `test_the_http_libraries_never_log_the_url` turns every level on and checks success, a 404 and
  a TLS failure.
- **The URL is never logged, stored or quoted (`lakana_worker.notify`).** Not in a log line, a
  `notification_deliveries` row (`last_result` is one of the fixed reasons), an audit detail
  (`NOTIFICATION_FAILED` carries run, job, event and reason, no actor), an exception text or an
  answer. A secret that is missing, revoked, undecryptable or without a `url` that starts with
  `http://` or `https://` fails the delivery with a reason that names the secret, never its
  value. An unexpected exception from the send is logged by its type only. Anyone with the
  deploy right can name a secret that is unbound or bound to the environment as a webhook. That
  reveals no value, but
  the stored reason does tell them whether that secret holds an `http(s)` `url`, whether that
  host is private or refused, and the status code it answers; the worker also POSTs run metadata
  (names, no data) to that URL. The model accepts this. `test_notify.py` seeds a URL and a signing
  key and searches the logs, the row and the audit details for every failure kind.
- **Delivery is at least once and never touches the run.** One row at a time is
  claimed, in its own transaction with a fresh database time, with `FOR UPDATE SKIP LOCKED` and a
  60 s lease that therefore starts with its send; the claim counts the attempt, so a worker
  killed mid-send still uses one of the five. A secret the worker cannot decrypt (its key, its
  version) is retried so that another worker can send it; a missing, revoked, old-format or
  URL-less secret fails at once. A worker with no usable secrets key starts no delivery loop. The result is recorded in a new transaction that matches
  the row only while its owner and exact lease expiry are still this worker's; a lost lease
  records nothing, and the next attempt carries the same delivery id. Nothing in delivery writes
  to a run or its tasks. `LAKANA_WORKER__NOTIFICATIONS=false` keeps a worker from delivering
  (for a worker without outbound access); a drain stops the loop from claiming.
- **Allow-list caution.** An allowed name skips every address check and may use http and any
  port, so a name whose DNS record (or CNAME) points at `169.254.169.254` reaches the metadata
  service. List only names whose DNS you control; never `*.domain` where others can create
  records (dynamic DNS, tenant domains). An entry may not end in a number, so no IP address is
  allowed and `*.0.0.1` is refused.
- **The proxy step.** With `LAKANA_WEBHOOK__PROXY` the proxy resolves the name again, so an
  attacker's DNS can answer the worker with a public address and the proxy with an internal one.
  Deny internal destinations in the proxy's ACL. For squid:
  `acl to_internal dst 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 127.0.0.0/8 169.254.0.0/16 100.64.0.0/10 ::1 fc00::/7 fe80::/10`
  then `http_access deny to_internal` before any allow rule. The worker still needs its own DNS
  to resolve the name, even with a proxy. An `https` proxy's certificate is verified with
  `LAKANA_WEBHOOK__CA_BUNDLE`.
- **Residuals:** ISATAP addresses (`2001:db8::5efe:10.0.0.1` forms) and an operator-specific NAT64
  prefix (RFC 6052) cannot be recognised and are accepted; they reach an internal IPv4 only
  through a translator or router the operator runs. A lookup that times out holds its thread
  until the system resolver gives up (16 threads).

## CI OIDC verification (#15)

`lakana_core.ci_oidc` verifies the OIDC ID token of a CI job (GitHub Actions, GitLab CI). It is the
first part of a second authentication path; the exchange endpoint, the trust rules and the single
use of each `jti` are the next section. `test_ci_oidc_verification.py`, `test_ci_oidc_jwks.py`,
`test_ci_oidc_config.py` and `test_net_https_json.py` pin each line, with locally generated RSA keys
and a fake fetcher; no test reaches the network.

- **The order of the checks** (`IdTokenVerifier.verify_id_token`; each refusal is an
  `IdTokenRefused` with a stable `RefusalCode` and a fixed message that never quotes the token or a
  claim):
  1. at most 16 KiB (`token_too_large`), then three base64url segments whose header and payload are
     JSON objects with no member twice (`malformed`): parsers disagree on which duplicate wins, so
     the claims checked must be exactly the ones signed;
  2. the header's `alg` is in `LAKANA_CI_OIDC__ALGORITHMS` (`algorithm_not_allowed`);
  3. `jku`, `x5u`, `x5c`, `jwk` and `crit` in the header are refused (`header_not_allowed`): a key
     the token names for itself proves nothing;
  4. a `kid` (`missing_key_id`);
  5. the **unverified** `iss` is exactly one of `LAKANA_CI_OIDC__ISSUERS` (`issuer_not_allowed`), no
     normalisation, so `https://gitlab.com/` is not `https://gitlab.com`;
  6. the key by `kid` from that issuer's cache (`unknown_key`, `keys_unavailable`); it must be RSA,
     not bound by its JWK's `alg` to another algorithm (`key_mismatch`) and at least 2048 bits
     (`weak_key`);
  7. the signature, by PyJWT's `PyJWS.decode_complete` with that one algorithm and that one key
     object (`bad_signature`); the signature binds the `iss` read in step 5;
  8. `aud` is, or is a list that contains, `LAKANA_CI_OIDC__AUDIENCE` (`audience_mismatch`);
  9. `exp`, `iat` (required) and `nbf` (optional) are integers (`claim_missing`), with 60 s of skew:
     expired (`expired`), `nbf` or `iat` in the future (`not_yet_valid`), `iat` older than
     `LAKANA_CI_OIDC__MAX_TOKEN_AGE_SECONDS`, default 900 (`too_old`), `exp - iat` over a day
     (`lifetime_too_long`);
  10. `sub` and `jti` are non-empty texts (`claim_missing`).
- **Issuer before network.** Steps 1 to 5 use the token alone. Only a token whose `iss` is a
  configured issuer reaches the key cache, so an attacker's token can make the server fetch
  nothing but a configured issuer's own discovery document and keys; the cache itself refuses an
  issuer it was not built with. A random `kid` refreshes an issuer's keys at most once per 60 s,
  whatever the reason, so unknown key ids cannot turn the server into a request generator.
- **Algorithm confusion.** `none` and every `HS*` are refused when the settings load, and only the
  RSA algorithms (`RS256`/`384`/`512`, `PS256`/`384`/`512`) are supported. The verifier also refuses
  any algorithm outside that set before PyJWT sees it, so even a verifier handed `HS256` by
  mistake never checks an HMAC keyed with the issuer's public key (a test does exactly that).
  PyJWT is given the key object, never a PEM text, and one algorithm, never the header's choice
  among several.
- **Keys** (`JwksCache`): the discovery document comes from `<issuer>/.well-known/openid-configuration`
  on the issuer's own host and must name the issuer exactly; its `jwks_uri` must be `https` on the
  issuer's host or on a host of `LAKANA_CI_OIDC__ALLOW_HOSTS` (exact names, no wildcard, no IP),
  without userinfo, and the fetcher checks it again. Keys are fresh for 1 h; when a refresh fails
  the last good keys stay usable for 24 h past their freshness and then every lookup fails closed
  (`keys_unavailable`). Only public RSA signing keys of at most 8192 bits are kept (`use` absent or
  `sig`, no private member); two keys with one `kid` make the whole set unusable. Lookups of fresh
  keys take no lock; one refresh per issuer runs at a time, and the threads that wait for it use
  its result. A failed refresh logs the issuer (an operator setting) and the fixed reason.
- **The fetcher** (`lakana_core.net.https_json`): `https`, port 443 and an allowed host name only
  (never an IP literal), one lookup under 5 s, refused if **any** address is internal (the same
  `is_internal` as the webhooks), except for a host on `LAKANA_CI_OIDC__ALLOW_HOSTS` (below), then
  a connection to the checked address with the name as TLS
  server name; `trust_env=False`, no redirect (a 3xx is a refusal), only a 200, `Accept-Encoding:
  identity` and a refusal of any other `Content-Encoding` (no decompression bomb), at most 64 KiB
  counted while reading, 10 s for the whole request. Deep JSON nesting ends as `NOT_JSON`, never as
  an exception. `LAKANA_CI_OIDC__PROXY` and `LAKANA_CI_OIDC__CA_BUNDLE` work as the webhook ones do:
  through a proxy the name cannot be pinned, so the proxy must refuse internal destinations.
- **The settings refuse to start a wrong configuration**, naming the variable and the fix: an issuer
  that is not `github`, `gitlab` or an `https` URL with a host name and no port, credentials, query
  or trailing slash; issuers without `LAKANA_CI_OIDC__AUDIENCE` (there is no public-URL setting to
  derive it from); `none`, `HS*` or an unsupported algorithm; an allowed host that is a pattern or
  an address. Empty issuers turn the feature off (`disabled`).
- **Seams for the exchange.** `VerifiedIdToken` carries all claims, the issuer, `sub`, `jti` and the
  expiry; the caller must accept each `jti` once (until its expiry) and match its trust rules
  against the claims. `RefusalCode` is what the rate-limited `OIDC_EXCHANGE_REFUSED` audit row
  records.
- **An issuer on a private address** (a self-hosted GitLab on an internal network) needs two
  settings: its URL in `LAKANA_CI_OIDC__ISSUERS` and its host name in
  `LAKANA_CI_OIDC__ALLOW_HOSTS`. Only a host **exactly** on that list may resolve to a private
  address (10/8, 172.16/12, 192.168/16, 100.64/10, `fc00::/7`), for the discovery document and
  the keys alike; the issuers' own hosts are not exempt unless listed, and every other host must
  be public. Even a listed host is refused when any of its addresses is loopback, link-local
  (`169.254.0.0/16`, `fe80::/10`, so 169.254.169.254), unspecified, multicast or reserved, a
  known cloud service address outside link-local (`fd00:ec2::254`, `fd20:ce::254`,
  `100.100.100.200`, `192.0.0.192`, and Azure's WireServer `168.63.129.16`, which sits in a
  public range and so is refused for unlisted hosts too, #543), or an
  IPv6 form that carries such an IPv4 address (`is_never_reachable`). Since #243
  `LAKANA_WEBHOOK__ALLOW_HOSTS` applies the same rule (with a loopback exception for the entry
  `localhost`), and it still exempts the scheme and the port. Pinning, `https` on 443, no redirects, the 64 KiB cap and the deadlines
  still apply. As with the webhooks, list only names whose DNS you control: whoever controls
  a listed name's DNS can point it at any private address.
- **Residuals:** the `typ` header is not checked; `aud` and the issuer's own key set keep other
  tokens of the same issuer out.

## The check for a newer release (M9)

`lakana_server.update_check` asks `pypi.org` which release of `lakana` is the newest; the page for
operators is `docs/site/explanation/what-leaves-the-machine.md`, which must stay exactly true.

- **Opt-in, the maintainer's decision.** Without `LAKANA_UPDATE_CHECK__ENABLED=true` no task, no
  thread and no HTTP client is made (`update_check_of` returns `None`); a server that is not a
  release never asks.
- **What is sent** is one `GET` a day and server process with the user agent `lakana`: no version,
  id or count. Never add one. Without a proxy the machine's resolver also gets the name.
- **The fetcher** is `https_json.fetch_listing`: the checks of `fetch_json` (one allowed host, port
  443, public addresses, pinned connection, no redirect, no content encoding, one deadline) with a
  limit and a media type of its own. `fetch_json` and `post_form_json` keep 64 KiB.
  **With a proxy, `fetch_listing` alone looks nothing up:** the proxy resolves the name, and no
  address is checked. That is safe only because the host is a constant of Lakana (`INDEX_HOST`)
  and TLS still verifies its name through the tunnel; never pass it a URL that is input.
  `fetch_json`, `post_form_json` and the webhooks look up and check the name also with a proxy.
- **The answer is untrusted.** `newest_release` keeps the highest `N.N.N` (numbers of at most six
  digits) with a wheel that is not yanked; when all are yanked, nothing is newer (`ok`). What is no
  list, or a list without a single Lakana release, is `failed`, and a failed check drops the version it knew. Nothing else
  is stored or answered; a log line carries one of the fixed reasons, one of which holds the HTTP
  status number of the answer ("the server answered 503"), and no other part of it. The CLI and the
  interface test the version's form again and build the links themselves.
- **Who sees it:** `detail.update` of `GET /api/v1/status`, so only those who see `detail`. It
  changes neither the state nor `/readyz`, and no route starts a check or an upgrade.

## CI OIDC exchange and CI tokens (#15)

User documentation: `docs/site/reference/ci-trust-rules.md`. Threat model: "CI OIDC exchange
(#15)". This section is what a reviewer of code in this area has to know.

- **Trust rules** (`lakana_core.ci_oidc.rules`, table `ci_trust_rules`): issuer (one of
  `LAKANA_CI_OIDC__ISSUERS`, presets resolved), an active `SERVICE_ACCOUNT`, environment and
  repository (all by id; issuer, environment and repository never change), kinds (`deploy`,
  `dry_run`; never rollback or undeploy), exact-match claim conditions. Required: the numeric id
  claim (`id_claim`: `repository_id` for `GITHUB_ISSUER`, `project_id` for every other issuer,
  which the settings only accept as GitLab), digits only, `ref` or `environment`, and one claim of
  `trigger_claims` (decided 2026-10-20): `event_name` or `environment` for GitHub (a
  `pull_request_target` run has the base branch as `ref`), `ref_protected`, `pipeline_source` or
  `environment` for GitLab (a `ref` pin alone also matches the branch while it is unprotected and
  pipelines of every source: schedules, triggers, web, API; a fork's merge request pipeline
  carries the fork's `project_id`, which the id pin already refuses). `update` and `enable` check the stored conditions again;
  `rule_problem` makes a stored rule that fails them match no exchange and appear in `explain` as
  not allowed. Reserved
  claims (`iss`, `aud`, `exp`, `iat`, `nbf`, `jti`), more than 16 conditions, a non-text value,
  an empty one, one over 255 characters or with a control character are refused.
  `CiTrustRuleService` has eight call sites of `authorize_admin_only(..., MANAGE_TOKEN)` (a rule
  lets CI act as an account, which is issuing it a token), each in `test_admin_only_call_sites`'s
  `_GUARDED`. Every change records `CI_TRUST_RULE_*` in its transaction and raises `revision`
  (enable and disable too, a repeat changes nothing); a token is valid only under the revision it
  was issued with.
- **Matching** is `condition_mismatches`, the one function of the exchange and of `explain`: the
  claim must be present, a `str`, and equal. No case folding, no strip, no coercion (`123` never
  matches `"123"`, `["x"]` never matches `"x"`). Only enabled rules of the verified issuer for the
  requested environment (live) and repository count; two matches refuse as ambiguous.
- **The exchange** (`CiTokenService.exchange`, `POST /api/v1/auth/oidc/token`; the route reads
  at most 16 KiB itself, `streams_its_own_body`, and runs the synchronous verifier in the
  threadpool with a session of its own): verify; record `jti_digest(issuer, jti)` in
  `ci_oidc_jtis` and **commit before matching**, so a refused exchange still uses the ID token
  up and one ID token probes one environment and repository at most (a concurrent duplicate fails
  on the primary key); rows whose ID token expired more than the 60 s skew ago are swept in that
  transaction. Then rules, an active service account, and for a rule with `deploy` a `sha` claim
  of 40 lower-case hex digits (`valid_sha`). The `CiToken` (`lakana_ci_<key id>_<secret>`,
  SHA-256 of the secret, like a PAT) stores rule, revision, principal, environment, repository,
  kinds, `sha`, `jti_sha256`, TTL `LAKANA_CI_OIDC__TOKEN_TTL_SECONDS` (3600, 60 to 21600), and
  `OIDC_TOKEN_EXCHANGED` is recorded as the service account in the same transaction.
- **What a refused caller learns** (decided): a verifier refusal answers 401 with its
  `RefusalCode` message, a replay 401 with its own; everything after verification (no rule,
  ambiguous, unknown environment or repository, inactive principal, missing commit) answers one
  403 text that echoes the requested names only. The server records `OIDC_EXCHANGE_REFUSED`
  through `app.state.oidc_exchange_audit_limiter` (an `AuthAuditLimiter` of its own,
  `LAKANA_AUDIT__SIGN_IN_FAILURES_PER_IP_PER_MINUTE`): `code`, the issuer only when it is a configured one
  (`_claimed_issuer` reads the unverified `iss` of a refused token and keeps it only then), and the
  requested names, `jti_sha256` and rule ids only after verification. Never the JWT or the token.
  The 422 for a bad body names fields, never values (`hide_input_in_errors`).
- **Authentication** (`get_principal`, prefix `lakana_ci`): `CiTokenService.verify` → hash
  lookup, not expired, then `resolve_ci_scope` (fresh reads, `populate_existing`): rule exists,
  enabled, same revision, same principal, environment and repository; principal an active
  `SERVICE_ACCOUNT`; environment live; repository exists. The result is
  `PrincipalRef.ci_scope` (`CiScope`: token, rule, environment and repository with ids, kinds,
  `sha`, `used`). Sign-ins are bounded like PATs (`("ci", key_id)`).
- **The authorizer** (`GrantAuthorization._ci_scope_refusal`, before any grant): a CI-scoped
  principal may only `DEPLOY` on an `ENVIRONMENT` securable that is its environment. Not
  `READ_ENVIRONMENT` (narrower than the design's "DEPLOY and READ_ENVIRONMENT": nothing the CI
  flow needs reads it, since `DeployService.get` takes the `DEPLOY` branch), no table, namespace or
  instance action. The grants still decide `DEPLOY`. `GrantService.explain` treats a CI token like
  a task token: never "about oneself".
- **Every `DEPLOY` check** decides the rest (`lakana_core.ci_oidc.scope`; refusals are audited
  as `AUTHORIZATION_DENIED` with `reason: ci_token` through the denial limiter):
  - `DeployService.submit`: `check_ci_request` (its environment and repository by id, a kind in
    `kinds`, never a rollback, a deploy only with a `sha`, and only of it: no ref means the
    `sha`, another ref is refused), `deploy_runs.ci_token_id` set, and `use_ci_token` in the same
    transaction (one conditional `UPDATE` on unused, unexpired, same rule, rule enabled at the
    same revision). A second submission, of either kind, is refused.
  - `DeployService.get`: only a run whose `ci_token_id` is the token's; any other is the same 404
    as a missing one.
  - `DeployService.authorize_deploy` (the worker, `run_deploy`): `ci_scope_for_run` resolves the
    run's token again (missing, another principal, or invalid: refused; an expiry since queuing is
    not), `DEPLOY` is authorized with the scope, `check_ci_request` again, and a deploy's
    `requested_ref` must be the `sha`. After the fetch, `DeployService.check_ci_commit` refuses
    another commit. The table checks of the deploy use the account without the scope, as any
    deploy.
  - `DeployService.undeploy`, `JobService.pause`, `resume`, `notify_test` and `delivery`:
    refused (`refuse_ci_token`, before their own check).
  - The jobs a CI deploy starts after it (`on_deploy: true`, `jobs/on_deploy.py`) are authorized
    as the account **with** the token's scope. Only the rule's explicit opt-in
    `start_on_deploy_jobs` allows them (`GrantAuthorization._ci_deploy_job_start`: `RUN`, its own
    environment, and only while the worker marks the scope `starting_deploy_jobs`); otherwise
    `RUN` is refused and the deploy names each job (`lacks_run`). The token is refused every other
    run either way (threat model, "CI OIDC exchange", residual 7). Pins: `test_ci_deploy_jobs.py`,
    `test_deploy_ci_token.py`.
  - `test_ci_token_enforcement.py::test_every_deploy_check_is_covered` lists every function in
    `packages/*/src` that names `DEPLOY` and fails on a new one; add it there with a test.
    `GrantService.may_deploy_somewhere` (whoami's `may_deploy`) only asks, with `permits` under
    the token's scope: a CI token answers for its own environment only, and nothing is audited
    (pin: `test_may_deploy_somewhere_for_a_ci_token_is_its_scope_only_and_records_nothing`).
- **No foreign key on `deploy_runs.ci_token_id`** (like `QueryRun.task_token_id`): a missing
  token row must not make the run look like one no CI token queued; the worker refuses it.
- **Tests:** `test_ci_trust_rules.py`, `test_ci_oidc_exchange.py`, `test_ci_token_enforcement.py`
  (core), `test_deploy_ci_token.py` (worker: the signed commit, another fetched commit, a rule
  disabled after queuing, a tampered ref), `api/platform/test_ci_oidc.py` and
  `test_ci_trust_rules.py` (server), `sdk/test_sdk_ci_trust.py`. Locally signed keys and a fake
  fetcher; nothing reaches the network.
- **Review checklist:** a new `DEPLOY` check decides what a CI token may do there; a new action
  stays refused for a CI scope unless it is `DEPLOY`; nothing logs or records a JWT or a
  `lakana_ci_` token; a refusal after verification keeps the one text.

## OIDC sign-in (#32, PR 1)

People sign in to the web interface through the organisation's identity provider: the
authorization-code flow with PKCE against the one provider of `LAKANA_OIDC__ISSUER`. Off without an
issuer; with one, the server does not start without `LAKANA_OIDC__CLIENT_ID`,
`LAKANA_OIDC__CLIENT_SECRET`, `LAKANA_UI__ENABLED=true` and `LAKANA_UI__PUBLIC_URL`
(`test_settings.py`). Only a person whose provider identity is already linked to their account signs
in; linking, the token window and `lakana login` are the next pull requests of #32. Threat model:
"OIDC sign-in (#32)".

- **Empty settings and half configurations** (#853). An empty or blank value of any
  `LAKANA_OIDC__` or `LAKANA_CI_OIDC__` setting counts as not set (`without_empty_values`, a
  before-validator on `OidcSignInConfig` and `CiOidcConfig`), because Compose passes an empty
  value for every `${VAR}` line. A half configuration still fails closed at start-up: an issuer
  without a client id or secret, and a client id or secret without an issuer (empty or unset), stop
  the server with a message naming the variable, so a lost issuer line cannot quietly turn single
  sign-on off and let people offboarded only at the provider in with their passkeys
  (`test_a_client_setting_without_an_issuer_is_refused`,
  `test_only_an_empty_issuer_or_client_setting_stops_the_server`). Turning sign-in off means
  leaving the issuer, the client id and the secret all empty or unset. On CI, issuers without an
  audience stay refused, and an empty algorithm list is the default `RS256`, never "any".
- **One verification path with CI.** `lakana_core.oidc` holds the ID-token checks and the key cache
  that CI OIDC used (above); `lakana_core.ci_oidc.jwks` and `.verification` are bindings with the
  same names, signatures, codes and messages, and no `test_ci_oidc*` file changed. CI still requires
  a `jti` and checks no `azp`, `nonce` or `typ`; its `RefusalCode` keeps its 18 values, and a
  refusal of the shared code is turned into CI's by its value.
- **The provider's address** (R2). The issuer is checked like CI's, without presets: `https`, a host
  name, no credentials, query, fragment or trailing slash, at most 255 characters
  (`test_issuer_is_checked_like_ci`). It may name a port (maintainer decision of 2026-11-20): the
  fetcher then allows 443 and that port for every request to the provider (`KeySource.ports`,
  `check(..., ports=)`); loopback, link-local and metadata addresses stay refused on every port
  (`test_the_issuers_port_never_opens_loopback_or_metadata`). Discovery's `authorization_endpoint`,
  `token_endpoint` and `jwks_uri` must each be `https`, without userinfo, on the issuer's host or a
  host of `LAKANA_OIDC__ALLOW_HOSTS` (`test_token_endpoint_on_a_foreign_host_is_refused`,
  `test_authorization_endpoint_must_be_https`). Every request to the provider, the token endpoint's
  too, goes through `lakana_core.net.https_json`: `post_form_json` has `fetch_json`'s checks (pinned
  address, no redirect, `trust_env=False`, 200 only, 64 KiB, 10 s per request), and its
  `FetchFailed` never contains the form or a header (`test_post_reason_never_contains_the_secret`,
  `test_post_refuses_a_redirect_and_a_large_answer`, `test_post_refuses_a_metadata_address`).
  Authlib (BSD-3-Clause, `>=1.6`; an import contract keeps it in `lakana_server`) builds the
  authorization URL, the S256 challenge and the token request's body; its HTTP client is never used.
- **The ID token** (R4, `OidcProvider.rules`): the shared order, then `typ`, when present, is `ID`
  (Keycloak marks access tokens `Bearer`), and the header's `typ` is not `at+jwt` (an RFC 9068
  access token, `test_an_rfc_9068_access_token_is_refused_by_its_header`); `aud` contains the client
  id; `azp`, when present, is the client id, and is required when `aud` has more than one member;
  `iat` at most 600 s old and a lifetime of at most a day; `nonce` equals the flow's (compared in
  constant time); `sub` present and at most 255 characters; no `jti` required (Entra ID sends none).
  The algorithms are discovery's `id_token_signing_alg_values_supported` that Lakana supports (RSA
  only), `RS256` when it lists none. Only the `id_token` member of the token answer is read
  (`test_sign_in_rules_refuse_an_access_token`, `test_azp_must_be_ours_when_present`,
  `test_two_audiences_need_azp`, `test_nonce_must_match`, `test_token_confusion_is_token_invalid`).
- **The flow** (R5, R6, `lakana_core.identity.oidc_flows`): `start` stores the SHA-256 of `state`
  and of the flow cookie's random value, the nonce and the PKCE verifier in `oidc_flows`; the flow
  expires after 10 minutes. The callback takes the flow only when `state` and the browser's flow
  cookie name it together, in one conditional `UPDATE`, committed before anything else, so a `state`
  from another browser's flow or a callback without the cookie signs nobody in and a replayed
  callback finds nothing (`test_callback_with_another_browsers_state_is_refused`,
  `test_a_replayed_callback_is_refused`). The callback never starts a session: it writes the outcome
  on the flow and always answers 303 to `<public_url>/sign-in/oidc`. That page calls `finish`, a
  same-origin POST (the guard's `Origin` rule applies), which takes the flow once, starts the
  session with a fresh id (a presented session ends as `replaced`) and returns the CSRF token in its
  body, as every sign-in does (`test_finish_replaces_the_presented_session`,
  `test_finish_without_the_flow_cookie_is_refused`, `test_finish_works_once`). The person is found
  by `(oidc_issuer, oidc_subject)` only, unique together; `email` and `name` are shown, never
  matched (`test_same_email_on_another_account_does_not_match`, `test_one_identity_per_account`).
- **The flow cookie** (R7): `__Host-lakana_oidc` over HTTPS, `lakana_oidc_<port>` on localhost;
  `HttpOnly`, `Path=/`, `Max-Age=600`, `Secure` over HTTPS, `SameSite=Lax` (a `Strict` cookie is not
  sent on the provider's cross-site redirect); 32 random bytes; it does not start with
  `lakana_session`, so neither the guard nor `get_principal` takes it for a session
  (`test_the_flow_cookie_over_https`,
  `test_start_sets_the_flow_cookie_and_answers_the_authorization_url`).
- **The return path** (R13, `safe_return_to`): `return_to` comes in `start`'s body and stays on the
  server; it is kept only as a path with one leading `/`, no `//` or `\` (also percent-encoded), no
  control or format character, at most 2048 characters, not a sign-in page, and is otherwise `/`.
  `finish` returns it and the page navigates inside the app; no redirect carries it
  (`test_return_to_is_kept_only_when_it_is_an_app_path`,
  `test_callback_always_redirects_to_the_public_url`).
- **The client secret** is a `SecretStr`, masked in Settings › Configuration, sent only to the token
  endpoint (`client_secret_basic`, form-urlencoded per RFC 6749 2.3.1, unless the provider lists
  only `client_secret_post`), and is in no answer, log line or audit row
  (`test_the_client_secret_is_sent_basic_and_never_logged`, `test_secrets_are_hidden_in_errors`).
  The access log writes the callback's query (the code and the state) as `?…`
  (`test_callback_query_is_not_in_the_access_log`).
- **Refusals and limits.** `start` has two limiters of its own with the passkey options' rates
  (`test_start_is_rate_limited`). Every refusal is a 403 `oidc_sign_in_refused` with a `reason`
  (`not_linked`, `deactivated`, `token_invalid`, `provider_unreachable`, `provider_refused`,
  `flow_expired`) and one `SIGN_IN_OIDC_REFUSED` row, written only when `auth_audit_limiter` admits
  the client (`test_refusal_rows_are_rate_limited`); a provider that answers badly (another issuer
  in discovery, a foreign token endpoint, a 302, 500 or 70 KiB answer, a metadata address) is a
  reason, never a 500 (`test_unreachable_provider_is_a_reason_not_an_error`). A start (sign-in,
  invite, recovery link, profile link, step-up) does not send the browser to a provider that is
  down: it asks `JwksCache.current_discovery`, which fetches discovery and keys again once the
  latest fetch is `REFRESH_INTERVAL_SECONDS` (60 s) old and refuses when that fetch failed, so a
  start adds at most one fetch per minute and no new destination. A start never waits for a fetch
  another request runs (up to about 25 s against a provider that drops packets): it answers from
  the latest finished fetch, refused when that failed or none has finished
  (`test_a_start_during_a_fetch_does_not_wait_for_it`,
  `test_a_start_returns_while_another_request_holds_the_lock`); only the request that runs the
  fetch waits for it. Maintainer decision (#865, 2026-11-28): this, not a strict refusal while a
  fetch runs, because a healthy provider is re-fetched every minute and a strict refusal would show
  "can't be reached" for a provider that is up. Any exception from a fetch counts as failed
  (`last_failed`, set once the fetch has ended). The refusal is a fixed sentence per purpose
  that names the provider (an operator setting) and the next step; the fetch error and the issuer
  URL stay in the log (`_unreachable` in `test_oidc_sign_in.py` checks both), and it is recorded as
  `provider_unreachable` (#854,
  `test_start_with_a_provider_that_went_down_says_so_instead_of_sending_the_browser`). Callbacks
  and token checks keep the stale cache as before. Each request to the
  provider has its own 10 s deadline; a callback with a cold cache makes up to three in a row
  (discovery, keys, token endpoint), so it answers within about 30 s at worst. A success is
  `SIGN_IN_OIDC` with `iss`, `sub`, the session's key id and the peer, and sets
  `last_provider_sign_in_at`; the session is `via="oidc"` and is **no** step-up touch: a provider
  may answer silently from its own session (an unlocked browser, a days-old IdP cookie), so a
  provider sign-in proves no fresh presence. Provider step-up, with `prompt=login`, `max_age` and a
  required `auth_time` (maintainer decision 5), is PR 2's; until then a linked person confirms
  step-up with a passkey (`test_linked_person_is_signed_in`,
  `test_a_provider_sign_in_is_no_step_up_touch`).
- **Residuals:** provider-initiated logout does not end a Lakana session (a non-goal). One way in
  per linked person and provider step-up landed with PR 2 (below).

## OIDC sign-in (#32, PR 2)

People Lakana knows link their provider identity; nobody is created by the provider. A linked
person signs in only through it, steps up there, and uses their personal tokens only within the
token window. Threat model: "OIDC sign-in (#32)".

- **L1, flow purposes** (`FlowPurpose`: `sign_in`, `invite`, `recovery`, `link`, `step_up`).
  `invite` and `recovery` start from the open `start` with the link's `link_id` and `secret`: the
  link is checked without being used (`LinkService.check_open`, a wrong secret answers like an
  unknown link, `test_start_with_a_wrong_secret_is_like_unknown`) and the flow keeps only its row
  id; the secret is never stored, logged or audited
  (`test_invite_through_the_provider_signs_in_and_links`). Every flow that links (`invite`,
  `recovery`, `link`) sends `prompt=login`, so the person sees the identity they bind, never one a
  shared browser's provider session answers silently
  (`test_every_link_flow_asks_the_provider_for_a_fresh_sign_in`). The finish uses the link by id with
  `redeem`'s conditional update, in the transaction that links and starts the session, so a link
  withdrawn or used meanwhile is `link_unusable` and creates nobody
  (`test_invite_withdrawn_after_start_creates_nobody`, `test_invite_used_twice_one_wins`). `link`
  (`/link/start`, a session with a fresh step-up) and `step_up` (`/step-up/start`, a linked person's
  session) keep the principal and the session; they finish at `/finish-in-session` only in that
  same session (`test_link_finish_from_another_session_is_refused`). The callback sends them to the
  fixed page `/sign-in/oidc/confirmed`, the others to `/sign-in/oidc`
  (`test_callback_redirects_link_flows_to_confirmed`); `finish` and `finish-in-session` answer 409
  for each other's flows and leave them usable
  (`test_finish_and_finish_in_session_refuse_the_other_purposes`).
- **L2, refusal reasons:** `identity_taken` (the sentence names neither account,
  `test_identity_taken_names_no_account`), `identity_mismatch`, `link_unusable`,
  `last_unlinked_admin`, `cannot_link_operator` (the bootstrap principal and service accounts,
  `test_bootstrap_principal_can_never_be_linked`), `already_linked`, `auth_too_old`. Each is a 403
  `oidc_sign_in_refused` with one rate-limited `SIGN_IN_OIDC_REFUSED` row carrying `iss` and `sub`.
- **One identity per account.** `OidcLinkService.link` updates the row only while it is unlinked
  (`unlinked_clause`: no subject, or a link to another issuer, L9), so a second finish for one person never overwrites a link made
  meanwhile and is refused `already_linked` (`test_a_link_made_meanwhile_is_not_overwritten`, on
  Postgres `test_two_finishes_linking_one_person_at_once`). It looks the identity up and refuses
  `identity_taken`; the unique constraint on `(oidc_issuer, oidc_subject)` decides a race, in a
  nested transaction, and the loser gets the refusal, never a 500
  (`test_two_accounts_linking_one_identity_one_wins`, and on Postgres
  `test_two_accounts_linking_one_identity_concurrently`).
- **L3, break-glass** (`lakana_core.grants.break_glass`), an invariant: whenever at least one
  active administrator is linked, at least one *unlinked administrator* remains, an active principal
  who holds ADMIN directly or through a group, is not linked and has a passkey that is not disabled,
  for the relying party the server records at start-up (`sign_in.rp_id`): a passkey of an earlier
  public address is no way in (`test_admin_through_a_group_counts`,
  `test_admin_without_a_working_passkey_does_not_count`, `test_only_passkeys_of_this_address_count`).
  Every change that can break it is refused when it would, under `lock_admin_count` (not row
  locks), after the access lock where one is taken. On the lowering side: linking the last one
  (`last_unlinked_admin`, `test_last_unlinked_admin_is_refused`), and with
  `LAST_UNLINKED_ADMIN_MESSAGE` (409) deactivating them, revoking their ADMIN, removing them from
  the group that holds it and deleting their last working passkey
  (`test_deactivating_the_last_unlinked_admin_is_refused`,
  `test_revoking_the_last_unlinked_admins_role_is_refused`,
  `test_removing_the_last_unlinked_admin_from_the_admins_group_is_refused`,
  `test_deleting_the_last_unlinked_admins_last_passkey_is_refused`). On the raising side
  (`assert_break_glass_on_raise`, review of #780): granting instance ADMIN to a linked person or to
  a group with a linked member, and adding a linked person to a group that holds it, so the order
  of two changes does not matter (`test_the_reviewers_counterexample_deactivate_then_grant`,
  `test_the_reviewers_counterexample_grant_then_deactivate`,
  `test_adding_a_linked_person_to_the_admins_group_is_refused`,
  `test_granting_admin_to_a_group_with_a_linked_member_is_refused`). An access apply checks the
  rule once, on the state it leaves (`test_an_apply_that_leaves_only_linked_administrators_is_refused`).
  Only the bootstrap principal is ever reactivated, and it is never linked. A change is refused
  only when the rule held before it: an instance that links nobody keeps today's rules, and one
  where it is already broken (a copy disabled) is not frozen
  (`test_lowering_the_count_is_allowed_while_no_administrator_is_linked`,
  `test_a_rule_already_broken_blocks_nothing`). On Postgres,
  `test_oidc_links_postgres_integration.py` races the last two linking at once, a link against a
  deactivation of the other, and a grant of ADMIN to a linked person against the deactivation of
  the last unlinked administrator, and a grant of ADMIN to a group against a new linked member in
  both orders (the grant reads the members only under the lock); the second waits on the lock and
  is refused. A change of the public address is recounted at start-up and logged while anyone is
  linked (`test_a_changed_address_with_people_linked_is_logged_at_start_up`).
- **Locks of a finish.** A provider finish that uses a link takes the administrator-count lock
  before the link's row lock, the order a withdrawal of the link keeps
  (`test_a_provider_finish_takes_the_admin_lock_before_the_links_row`). A provider sign-in, a
  recovery through the provider and an unlink lock the person's row and read it afresh before they
  decide (`locked_principal`), so no session started during an unlink survives it
  (`test_a_provider_sign_in_waits_for_an_unlink_and_gets_no_session`,
  `test_an_unlink_waits_for_a_provider_sign_in_and_ends_its_session`,
  `test_a_recovery_through_the_provider_waits_for_an_unlink`). `_complete` refuses an
  administrator's recovery link of a person who linked since `redeem` looked
  (`test_an_admins_recovery_link_of_someone_linked_meanwhile_needs_the_provider`). Link flows send
  `max_age=0` with `prompt=login` and need a fresh `auth_time`, as provider step-up does
  (`test_a_link_without_a_fresh_provider_sign_in_is_refused`).
- **L4, linking keeps passkeys stored and ends no session**
  (`test_link_from_profile_links_and_keeps_passkeys_stored`).
- **L5, recovery links.** An administrator's recovery link of a linked person answers 403
  `provider_sign_in_required` at `/links/redeem`, stays usable, and works through the provider only as
  the same identity (`test_admin_recovery_link_for_linked_person_needs_the_provider`,
  `test_recovery_of_a_linked_person_needs_the_same_identity`); `/links/describe` says
  `provider_only`. Of an unlinked person it may link them
  (`test_recovery_of_an_unlinked_person_may_link`).
  A recovery through the provider ends the sessions and notifies as a passkey recovery does, and
  deletes no passkey. The operator's recovery link of a linked administrator unlinks them on the
  passkey path (`PRINCIPAL_OIDC_UNLINKED`, reason `operator_recovery`, an `oidc_unlinked` notice to
  every administrator) and then registers a passkey: the break-glass path, whatever the provider
  says (`test_operator_recovery_unlinks_and_registers_a_passkey`). It revokes the person's personal
  tokens as L6 does (`PAT_REVOKED`, `source: operator_recovery`, attributed to the operator), so no
  token outside the window works again once its person is unlinked
  (`test_operator_recovery_revokes_the_linked_persons_tokens`).
- **L6, an administrator's unlink** (`DELETE /api/v1/principals/{name}/oidc-link`, ADMIN through
  `authorize_admin_only` with `MANAGE_TOKEN`, as it revokes tokens, and step-up; `OidcLinkService`
  is in the admin-only call-site check) deletes the passkeys, revokes every personal token (each `PAT_REVOKED` with `source:
  oidc_unlinked`, and the task tokens minted from it), ends every session (`oidc_unlinked`),
  withdraws every open sign-in link of theirs (`test_unlink_withdraws_the_persons_open_links`) and
  clears the identity, in one transaction (`test_unlink_deletes_passkeys_revokes_tokens_ends_sessions`,
  `test_unlink_needs_step_up_and_admin`). Unlinking oneself is 409 (`test_unlinking_oneself_is_refused`).
- **L7, the token window** (`sign_in.token_provider_window_days`, default 30, 1 to 365, changed with
  the session lengths and audited in `SIGN_IN_SETTINGS_CHANGED`). `PatService.verify` accepts a
  linked person's personal token only while `now < last_provider_sign_in_at + window`; otherwise 401
  with the next step, and the token is not revoked
  (`test_token_outside_the_window_is_401_and_not_revoked`, `test_a_provider_sign_in_reopens_the_window`,
  `test_window_change_applies_at_once`). Task and CI tokens are not personal tokens and are untouched
  (`test_a_task_token_an_administrator_minted_ignores_the_window`,
  `test_ci_trust_tokens_ignore_the_window`); the bootstrap principal is never linked. What a linked
  person's own personal token made stops with the window too (review of #780): a task token minted
  with it, and a session a local link started with it, which ends as `token_window`
  (`within_token_window`; `test_a_task_token_minted_with_a_linked_persons_token_ends_with_the_window`,
  `test_a_local_link_session_ends_with_the_window`).
- **L8, one way in.** A passkey sign-in of a linked person verifies and then answers 403
  `provider_sign_in_required`, audited through the refusal limiter (an unknown passkey still reads as
  today's 401); registering a passkey is refused the same way, also with a challenge issued before
  the link; passkey step-up answers 409 `provider_step_up_required`
  (`test_linked_person_passkey_sign_in_is_refused`, `test_linked_person_cannot_add_a_passkey`,
  `test_linked_person_step_up_options_is_409_provider`). Provider step-up asks `prompt=login` and
  `max_age=0`, needs the person's own identity and an `auth_time` no earlier than the flow's start
  less 60 s (without one, as Entra ID does unless it is configured, it is refused), and then writes
  the session's `last_touch_at`, which `require_step_up` reads as before
  (`test_step_up_start_asks_prompt_login_and_max_age_zero`, `test_provider_step_up_sets_the_touch`,
  `test_provider_step_up_with_old_auth_time_is_refused`,
  `test_provider_step_up_as_someone_else_is_refused`). Every operation of `STEP_UP_ROUTES` goes
  through for a linked administrator after a provider step-up
  (`test_a_linked_administrator_steps_up_through_the_provider`). `SessionOut.provider_linked` tells
  the interface which ceremony to offer.
- **L9, one definition of "linked", and the issuer change** (#809,
  `lakana_core.identity.provider_issuer`). A link keeps the issuer it was made with; the server
  records `LAKANA_OIDC__ISSUER` at every start, before the relying party (`record_oidc_issuer`,
  instance setting `sign_in.oidc_issuer`, `{"issuer": null}` with OIDC off), except a server
  with neither the web interface nor a public address: like the relying party, it leaves the record
  alone, or the server beside a second machine's workers would turn single sign-on off
  (`test_the_server_beside_the_workers_of_a_second_machine_leaves_single_sign_on_on`). Only a link to
  that issuer counts. Every question asks `is_linked(session, principal)` or filters with
  `linked_clause` / `unlinked_clause`: the passkey sign-in and registration refusal (L8), passkey
  vs provider step-up (`/step-up/options`, `/oidc/step-up/start`, and the step-up finish `_confirm`,
  which also refuses `identity_mismatch` for a link that stopped counting after the flow started,
  `test_a_provider_step_up_started_before_the_issuer_moved_is_refused`), `linking_refusal`
  (`already_linked`), the recovery paths (`_linked_needs_provider`, `_complete`,
  `_complete_for_provider`, the operator's unlink), `provider_link_of` (profile, Access › a
  person), `SessionOut.provider_linked`, `linked_count`, the break-glass count
  (`unlinked_admin_ids`, and `_linked_ids` on the raising side,
  `test_granting_admin_to_a_stale_linked_person_counts_them_as_unlinked`) and
  `linked_principal_for_sign_in`. After a change, or with OIDC off, a formerly linked person signs
  in with their passkeys, steps up with a passkey and may link again; the new link replaces the
  stale one and `PRINCIPAL_OIDC_LINKED` names it in `replaces` (`test_oidc_issuer_change.py` in
  core and server). A database no server of this release started (no row) counts every stored
  link, the stricter reading.
  - **The token window keeps every stored link** (maintainer decision on #809, so that
    "Offboarding reaches tokens" survives an issuer change). It alone asks `has_token_window`
    (any stored identity, of any issuer): `token_window_ends_at`, so `PatService.verify`, task
    tokens minted with a PAT, `lakana login` tokens and `token_window` session ends. A stale-linked
    person's tokens stop at the end of the window counted from their last provider sign-in, with
    `STALE_TOKEN_WINDOW_MESSAGE` (sign in with a passkey and link to the current provider), or
    with OIDC off `OIDC_OFF_TOKEN_WINDOW_MESSAGE` (ask an administrator to unlink you, then the
    recovery link and new tokens); linking again opens the current window
    (`test_a_stale_linked_persons_token_stops_at_the_window`,
    `test_with_oidc_off_a_linked_persons_token_stops_at_the_window`,
    `test_linking_again_gives_the_current_window`, and the server's
    `test_a_person_linked_to_another_issuer_counts_as_unlinked`). With OIDC off there is no
    provider to link to: an administrator's unlink (L6) accepts any stored link, and as always
    deletes the passkeys and revokes the tokens, so the person comes back with a recovery link and
    new tokens without a window (`test_an_administrator_unlinks_a_stale_link`). Nobody unlinks
    themselves; a sole administrator is unlinked by the server operator with the bootstrap token
    (a token caller needs no step-up, `test_the_operator_unlinks_a_stale_linked_sole_administrator`).
    `provider_link_of` shows a stale link to an administrator and the person, `stale: true` with
    the window's end, so Access › a person offers **Unlink** for it ("Linked to a provider that is
    no longer configured", `ProviderLink.tsx`).
  - **Ignored, never cleared.** Clearing would be irreversible on a start without the variable or
    with a typo, and an operator's unlink revokes tokens and deletes passkeys, which the design
    does not ask for here. So nothing is written to `principals`; the record writes one
    `SIGN_IN_SETTINGS_CHANGED` (actor none, `source: start-up`, `before.oidc_issuer` or, on a
    database's first record, `first_record: true`, `after.oidc_issuer`, `links_not_counted`). The
    start-up log names the people concerned (up to 20), tells the operator to deactivate in Lakana
    anyone who left at the old provider, and warns with the recovery command when the break-glass
    rule no longer holds (setting an old issuer back can count administrators' links again after
    their passkeys were removed meanwhile).
  - **Locks.** `record_oidc_issuer` takes `lock_admin_count` and only then reads the setting,
    afresh (`populate_existing`), never from the session's cache
    (`test_recording_reads_the_issuer_afresh_under_the_lock`; on Postgres
    `test_recording_the_issuer_waits_for_the_admin_lock_and_reads_afresh`): it changes who counts
    as linked, so it takes turns with every break-glass decision and with another server's record,
    and takes no row lock, keeping the admin lock's order. `link`'s conditional `UPDATE` uses
    `unlinked_clause`, so a link committed meanwhile is still never overwritten
    (`test_two_finishes_replacing_one_stale_link_at_once` on Postgres).
  - **No way in through a stale link.** A provider identity is matched by issuer and subject
    together, and the issuer is the configured one, so someone at the new provider with a stale
    link's `sub` finds nobody (`not_linked`) and may link their own account
    (`test_a_stale_link_signs_nobody_in_at_the_new_provider`,
    `test_a_stale_link_never_matches_an_identity_of_the_new_issuer`); a server still verifying the
    old issuer while another recorded a new one finds nobody either
    (`test_a_stale_link_signs_nobody_in_even_with_its_own_identity`). Step-up never accepts the
    provider for a stale link (`test_provider_step_up_is_not_offered_for_a_stale_link`).
  - **Residual:** a person offboarded only at the old provider, not deactivated in Lakana, gets
    their passkeys back with the change, as the design's "unlinked until they link again" implies
    (their tokens still end with the window); the start-up warning, the upgrade note and the
    settings reference tell the operator to deactivate them. Servers of one database with
    different issuers: the last one started decides, as for the public address.
- **Residuals:** a passkey disabled as a copy can take the last unlinked administrator (a security
  response, never refused); the operator's recovery is then the way in. A local sign-in link
  (`lakana server start --local`) still signs a linked person in, but only with their own personal
  token, within the window, and its session ends with it.

## OIDC sign-in (#32, PR 3)

`lakana login` gets its token through a browser: Lakana's own loopback and device grants over the
browser session (`lakana_core.identity.cli_grants`, `api/platform/cli_sign_in.py`), not the
provider's, so they work with every provider and with a passkey session. Threat model: "OIDC
sign-in (#32)".

- **C1, when the browser is used.** Only when stdin is a terminal does `lakana login` read
  `GET /api/v1/sign-in/oidc` (with no credential), and it opens the browser only when the answer
  says `enabled`. Any other answer, an unreachable server included, keeps the token prompt
  (`test_any_other_answer_of_the_info_route_prompts`, `test_an_unreachable_info_route_prompts`).
  Without a terminal nothing new is sent and the output is byte for byte today's
  (`test_without_a_terminal_an_oidc_instance_reads_the_token_as_today`); `--token-stdin` sends
  nothing new either (`test_token_stdin_is_unchanged`). `--paste` keeps the prompt on an OIDC
  instance; `--browser` and `--device` work on any instance with the interface on. When the
  browser does not start (`webbrowser.open` answers false or raises), the address stays on the
  screen and the next line names `--device`
  (`test_without_a_browser_the_url_and_device_are_named_at_once`).
- **C2, two sets of routes.** The browser's routes (`/api/v1/sign-in/cli/approvals`,
  `/device/describe`, `/device/approve`, `/device/deny`) need a browser session with its CSRF
  token; any token is 403 and a service account is refused (`test_approval_with_a_token_is_refused`,
  `test_automation_cannot_approve`). Approving needs step-up, a passkey or provider touch from the
  last 15 minutes (`test_approval_needs_step_up`, and both routes in `STEP_UP_ROUTES`). The command
  line's routes (`/api/v1/auth/cli/token`, `/device`, `/device/token`) take no credential and sit
  outside `/api/v1/sign-in`, because a program sends no `Origin` and the browser guard would refuse
  it; they take no cookie either, so a cross-site page gains nothing by calling them. They read at
  most 16 KiB and share one per-address and one per-network rate (the passkey options' values,
  `test_exchange_is_rate_limited`, `test_device_start_is_rate_limited`). Every route is 409 while
  the interface is off.
- **C3, the loopback grant.** The CLI listens on `127.0.0.1` only, on a port the system picks
  (`test_loopback_binds_only_127_0_0_1`), and opens `<url>/sign-in/cli?port&state&challenge&host`:
  none of them a secret. The confirmation answers a code of 32 random bytes, stored as its SHA-256,
  for 2 minutes, used by the first exchange right or wrong
  (`test_code_without_the_right_verifier_is_refused_and_burnt`, `test_code_works_once`,
  `test_code_expires_after_two_minutes`). The exchange needs the PKCE verifier (S256, compared in
  constant time), which only the CLI process holds: another program that reaches the port first
  gets a code it cannot use. The page sends the browser only to `http://127.0.0.1:<port>/`, with a
  port it checked to be 1024 to 65535 and the one the server stored and answered
  (`loopbackUrl`, `refuses a port outside 1024 to 65535`); nothing a link names becomes an
  address. The listener answers GET `/` only, refuses another `Host` and any `state` but its own
  (`hmac.compare_digest`), keeps waiting after a wrong one so no other program can end or answer
  the sign-in for a program that does not know the `state`
  (`test_wrong_state_is_refused_and_the_wait_goes_on`). The `state` is no secret from other users
  of the same computer (the terminal, the launcher's command line in `/proc`): such a user can race
  the browser with a code of their own session, and the CLI then saves their token and says whose
  (a residual in the threat model). It sends `Cache-Control:
  no-store` and `Referrer-Policy: no-referrer`, gives a silent connection 5 seconds, writes no log
  line (`test_the_listener_writes_no_log_line`), and gives up after 10 minutes with a sentence
  naming `--device` and `--paste`.
- **C4, the device grant.** `POST /api/v1/auth/cli/device` keeps the requesting client address
  (cut to 64 characters) and the start time; `/device/describe` answers both, and the page shows
  "Requested from <address>, <n> minutes ago." beside a warning to continue only for a sign-in one
  started a moment ago and never to enter a code someone sent (device-code phishing, RFC 8628 5.4;
  `test_the_requesting_address_is_kept_and_cut`, `device: names the address and the age`). It
  answers a device code (32 random bytes) and a user code of 8 letters from `BCDFGHJKLMNPQRSTVWXZ` (20^8 values, no vowels, no
  0/O, 1/I), both stored only as their SHA-256, for 10 minutes; the user code is compared without
  its dash and case (`test_user_code_matches_without_dash_and_case`), and a taken one is drawn
  again (unique index). The person types it in a signed-in browser, sees the computer and the
  token's name, and approves with step-up or denies. A person's device routes answer 429 past 5
  codes that open nothing in 10 minutes, counted per person so more sessions buy no more guesses
  (`test_wrong_user_codes_are_limited`). The count is in the database (`cli_wrong_codes`, by the
  database's clock) and taken before the code is looked up, under a lock on the person's row, so
  neither more servers nor requests sent at once buy more guesses (`lakana_core.identity.wrong_codes`;
  `test_the_wrong_codes_of_both_servers_count_together`). The poll answers `pending`, `approved` with the token once, `denied` or `expired`, and 429
  `slow_down` sooner than 5 seconds (1 second of jitter allowed) after the last poll
  (`test_poll_slow_down_is_429`, `test_denied_grant_never_yields_a_token`). Polls have buckets of
  their own at 120 times the start rate (`POLL_RATE`, the polls of 10 minutes of starts at the full
  rate: at the default rates 600 waiting sign-ins per address and 2,400 per network;
  `test_polls_have_buckets_of_their_own`); a poll too soon answers `slow_down` without a write,
  the interval counting from the last accepted poll (`test_a_too_fast_poll_writes_nothing`), so
  polls that arrive one after another drive no commit per request. Polls of one device code that
  arrive at once all pass that read; the acceptance itself is one conditional `UPDATE` (`WHERE
  last_polled_at IS NULL OR last_polled_at <= now - 4 s`), and a poll whose `UPDATE` matches no row
  answers `slow_down` too, so a burst drives one commit per interval
  (`test_two_polls_at_once_accept_only_one`); the SDK reads any 429 as `slow_down`, the CLI waiting
  5 seconds more and at least `Retry-After` (whole seconds, at most 60, the SDK's capped parser).
  The CLI stops at the code's expiry even if every poll is refused
  (`test_device_stops_at_the_codes_expiry_when_every_poll_is_refused`). The age on the page is the
  server's (`age_seconds`, never below 0), not the browser clock's. A denial is audited as
  `SIGN_IN_CLI_DENIED`.
- **C5, the token.** Issued at the exchange or the approved poll through `PatService.issue`, for the
  person who approved, with their browser session as the actor: the session is read again
  (`SessionService.verify_by_id`), so a session that ended, idled out or whose person was
  deactivated since gives no token (`test_no_token_once_the_approving_session_ended`,
  `test_no_token_once_the_person_was_deactivated_after_the_loopback_approval`, the same after the
  device approval); the touch is measured at the approval. Two exchanges of one code at once give
  one token (`test_two_exchanges_of_one_code_at_once_issue_one_token` on Postgres,
  `test_a_loopback_exchange_that_loses_the_race_gets_no_token`). Every refused exchange answers one
  sentence (`test_every_exchange_refusal_says_the_same_sentence`); one of a grant that exists is
  audited as `SIGN_IN_CLI_REFUSED` with `reason` `wrong_verifier`, `used`, `expired` or
  `session_ended`, at most once per grant: a conditional `UPDATE` sets `refused_at`, so a used or
  expired code replayed any number of times writes one row (`test_a_replayed_code_is_audited_once`),
  and an unknown code none. Named `lakana login on <host>`; the host must be 1 to 64 characters of
  `A-Z a-z 0-9 . _ -`, or the start and the approval answer 422 with a sentence, so the name the
  command line sends cannot write a sentence into the confirmation
  (`test_a_host_that_is_no_host_name_is_refused`); the CLI turns any other run of characters of
  the system's host name into `-`. A name the person already uses for a live token gets ` (2)`,
  ` (3)` (`test_taken_name_gets_a_number`). It works for 90 days (maintainer, 2026-11-20,
  `test_token_lives_ninety_days`); a new `lakana login` makes a new token and revokes none. A linked
  person's token stays bound by the token window (PR 2):
  `test_a_lakana_login_token_is_refused_outside_the_token_window` (401 past the window, working
  again after a provider sign-in). Audited as `SIGN_IN_CLI_APPROVED` and
  `SIGN_IN_CLI_TOKEN_ISSUED` (`id`, `kind`, `host`, `key_id`, and `peer`, the address that
  collected the token) beside `PAT_ISSUED`, with `SIGN_IN_CLI_DENIED` and `SIGN_IN_CLI_REFUSED`
  (`reason`); every event of a device grant also names `requested_from`, the address that started
  it, which outlives the grant's row for an incident review
  (`test_the_device_audit_names_the_requesting_and_collecting_addresses`); no code,
  verifier or token reaches a log, an audit row or the terminal
  (`test_routes_never_log_the_code_or_verifier`, `test_the_token_is_never_printed`).
- **C6, the confirmation page** names the token and the person ("Create the API token “lakana
  login on laptop-7” for kim?") as text, says "“laptop-7” is the name the computer gave itself;
  Lakana cannot check it.", refuses a link whose host is no host name (`refuses a host that is no
  host name`), marks hidden characters in anything the server sent (the walk of
  `hidden-characters.spec.ts`), says that
  the command line can then do everything the person can for 90 days (and for a linked person only
  while they keep signing in through the provider), and warns to continue only for a sign-in the
  person started a moment ago. The loopback page shows no requesting address: the browser itself
  brought the link, no request reached the server before the confirmation, and its code goes only
  to this computer's `127.0.0.1`. Create token asks for the touch
  before the POST and a cancelled touch sends nothing (`asks for the touch before creating`,
  `a cancelled touch sends nothing`). A signed-out visitor signs in first and comes back with the
  link's query: through the interface's history after a passkey sign-in, and through
  `safe_return_to` after a provider sign-in, which keeps exactly `/sign-in/cli` and
  `/sign-in/device` with their query (no fragment, no other spelling) and still turns every other
  `/sign-in…` path into `/` (`test_return_to_is_kept_only_when_it_is_an_app_path`).

## OIDC sign-in in the interface (#32, PR 4)

The web interface's side of the provider's flows (`ui/src/api/oidc.ts`, `ui/src/api/providerSession.ts`,
`ui/src/sign-in/ProviderReturn.tsx`). It adds no route; the server's checks are PR 1's to PR 3's.
Threat model: "OIDC sign-in (#32)".

- **I1, no replay after the provider (U2).** A guarded action of a linked person whose touch is
  stale sends nothing: `guarded` starts the provider step-up with the page's own path and query,
  sends the browser to the provider and throws `ProviderRedirect`, and the return page goes back
  there with a note that says to press the action again (`guarded sends a linked person through
  the provider and sends nothing`; e2e `a linked person's Create token goes through the provider
  and back`, which counts no POST before the second press). A write is never replayed after a page
  load: the interface keeps no body across it, so nothing typed (a token's name, a secret's value)
  is stored for the trip. The tab keeps only `{purpose, back}` in `sessionStorage`
  (`lakana.oidc.trip`), read once by the return page and removed. Every write a route guards with
  `require_step_up` goes through `guarded` but adding a passkey, where a person's first one has
  no touch to give and the 403 fallback asks when the server does
  (`packages/lakana-server/tests/test_step_up_ui.py` places every route of `STEP_UP_ROUTES`, so a
  new one fails until its caller is checked); the 403 `step_up_required` fallback of `api.request`
  (for a touch that ran out inside `guarded`'s 60-second margin) runs `confirmPresence`, which
  sends a person the server answers with 409 `provider_step_up_required` to the provider and retries
  nothing (`a guarded call whose touch runs out inside the margin goes to the provider and is not
  sent again`, `a linked person's connection create with a stale touch goes through the provider
  and sends nothing`). The device page keeps a typed user code in `sessionStorage`
  (`sign-in/keptCode.ts`) only while the browser is at the provider: the page takes and removes it
  when it opens again, and it is removed when the approval is answered, on Cancel, when the
  confirmation is refused, and when the page is left or shown again from the browser's history. The browser is sent only to an
  `https:` or `http:` address (`goToProvider`); a `javascript:` or `data:` one from a broken
  discovery document is refused.
- **I2, where the browser goes back to.** The page to open after a sign-in stays on the server
  (`return_to` of `start`, checked by `safe_return_to`); the interface follows the path the
  finish answers, or a path a tab kept, only when it is local, by the server's own rule for `return_to`
  (`sign-in/localPath.ts`): one leading `/`, no `//`, no `\`, no control or format character (a
  tab or line feed the browser drops would turn `/\t/evil.example` into `//evil.example`), none of
  these percent-encoded (decoded three times as Python's `unquote` decodes, a bad escape left as
  it is and the others decoded), at most 2048 characters, and no sign-in page but `lakana login`'s two
  confirmations (`isLocalPath`), else Home. The same rule now holds for the page a signed-out visit
  left in the history state (`cameFrom`), which a stored `//evil.example/x` no longer leaves to
  (`after sign-in follows only a local path`). Signing in through the provider from `lakana
  login`'s confirmation pages sends their path with the query as `return_to`, which
  `safe_return_to` keeps (`the provider's sign-in comes back to lakana login's page`).
- **I3, a link's secret.** Choosing the provider on an invite or a recovery link sends `link_id`
  and `secret` in the body of `POST /api/v1/sign-in/oidc/start` only, as `/links/redeem` does; the
  fragment was taken out of the address before the first request (`choosing the provider sends
  the link and removes the secret from history first`, e2e `an invite through the provider`).
- **I4, once per flow.** Each return page finishes its flow once per page load, also when the
  interface renders it again after the person's rights arrive (`ProviderReturn.tsx`, `Once`).
- **I5, names from the provider** (the display name, the issuer, a linked person's e-mail and
  name) are shown through `VisibleText` with hidden characters marked, as component slots of
  `Trans`, never as markup (`marks hidden characters in the provider name`, and the walks of
  `hidden-characters.spec.ts`). With OIDC off nothing mentions it and nothing but
  `GET /api/v1/sign-in/oidc` is read (`nothing mentions a provider when it is off`).
- **I6, refusals.** Each `oidc_sign_in_refused` reason has its own sentence with the next step, and
  `identity_taken` names no account; an unknown reason shows the server's sentence, marked.

## Git fetch hardening (M5b)

`lakana_worker.git.fetch_commit` and `check_access` (one shared setup, `_prepared`) are the only
code that runs git. They live in the worker so git, network egress and temp disk never touch the
API server. Every change to them keeps this checklist true; `packages/lakana-worker/tests/test_git.py`
pins each line.

- **Deployers never choose a URL.** Only `MANAGE_REPOSITORY` registers one; a deploy names a
  repository. URL, ref and local path are re-validated in the worker
  (`lakana_core.projects.git_input`, against the *current* `LAKANA_REPO_ROOTS`) before any argv is
  built, and the resolved local path is what git receives.
- **No option injection.** Refs follow `check-ref-format` and may not start with `-`; every
  user-supplied value follows `--end-of-options`; the URL is passed as `remote.origin.url`
  through `GIT_CONFIG_KEY_n`, never as an argument; hosts and paths may not start with `-`.
  Remote URLs may not contain `?` or `#`: `urlsplit` ends the host there and git does not, so
  `ssh://good.example?@evil.example/r` would validate one host and connect to another.
- **Minimal environment.** `PATH`, a private `HOME`, `LC_ALL=C`, `GIT_*` and, only when the operator sets
  `LAKANA_GIT__NO_PROXY`, the one `no_proxy` variable — no
  `LAKANA_*`, database, storage or KMS variable reaches git, ssh or the askpass helper.
  `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`, `GIT_TERMINAL_PROMPT=0`,
  `GIT_CEILING_DIRECTORIES` set to the parent of the work directory, so repository discovery
  never climbs out of the private temp root.
- **One protocol.** `protocol.allow=never` plus the repository's own (`https`, `ssh`, or `file`
  for `kind=local` only). `credential.helper` empty, `core.hooksPath=/dev/null`,
  `core.fsmonitor=false`, no submodules, `http.followRedirects=false`. No LFS: the commit is
  exported with `git archive` from a fresh bare repository, so no checkout or smudge runs.
- **Local repositories are fetched, never used in place**, from a path resolved under
  `LAKANA_REPO_ROOTS`. For `kind=local`, `git-upload-pack` runs *in the source repository* and
  reads its repo-level config: command-scope settings do not reach it, so the source's config
  is **not** ignored. What protects the worker is that upload-pack runs no working-tree,
  fsmonitor or hook code, and git refuses repo-level `uploadpack.packObjectsHook` by design.
  `test_local_repo_config_never_runs` and `test_local_upload_pack_hooks_in_the_source_config_never_run`
  pin `core.fsmonitor`, `core.hooksPath`, `uploadpack.packObjectsHook` and
  `core.alternateRefsCommand`, and a partial-clone promisor remote with an `ext::` URL.
  A repository owned by another uid (the Compose `./repos` mount) trips git's "dubious
  ownership" check inside upload-pack, so `fetch_commit` writes a private global config
  (`GIT_CONFIG_GLOBAL`, 0600, per fetch) whose `safe.directory` entries name exactly the resolved
  source and its `.git` — never `*`, never the fresh fetch target, never for https/ssh.
  A resolved path whose last component is `*` is refused at registration and again in the worker
  (`resolve_local_path`), because git reads `directory = "/repos/*"` as a prefix glob.
  `test_local_fetch_trusts_only_the_resolved_source_through_a_private_global_config` pins the file;
  the Compose smoke deploy pins the behaviour.
  `LAKANA_REPO_ROOTS` confines the *path*, not the *data*: a gitfile (`gitdir: /outside/...`),
  `objects/info/alternates` or `commondir` inside a root can point outside it, so roots must hold
  only trusted content. Minimum git: **2.45.1 or newer**, or one of the security lines 2.39.4, 2.40.2,
  2.41.1, 2.42.2, 2.43.4, 2.44.1 (they honour `GIT_NO_LAZY_FETCH`, which the worker also sets, so
  a promisor remote in the source cannot make upload-pack fetch).
- **Credentials.** In memory, and in 0600 files (askpass 0700) under a 0700 directory inside
  the fetch's own directory in the work directory, removed in `finally`. A username (which may
  contain `@ / % #`) reaches git only through the askpass helper, never inside the URL. SSH
  uses `-F /dev/null`, `StrictHostKeyChecking=yes` against the repository's `ssh_known_hosts`
  only, `BatchMode`, no agent, `IdentitiesOnly=yes` (and `IdentityFile=none` without a deploy key:
  ssh resolves `~` from the passwd entry, not `$HOME`, so the worker user's own `~/.ssh` keys
  would otherwise be offered). Never in argv, logs, audit details or `error_message`.
- **Errors.** stderr is redacted (the token, its basic-auth encoding, the key, any URL
  userinfo) and truncated; 401, 403, 404 and "not found" all become
  "repository not found or credential rejected".
- **Defence in depth.** `transfer.fsckObjects=true` rejects malformed objects at fetch. Every
  git command (and `git archive`) runs in its own session and a timeout kills the whole process
  group, so `git-remote-https` and `ssh` die with it. A `git archive` that reaches its deadline
  fails even if git already exited 0 (output may still sit unread in the pipe), and git's exit
  status is checked; those two are what guarantee a cut-off archive is not extracted. An archive
  without tar's end-of-archive marker (two zero blocks) is also refused, which catches most cuts
  but not all: one that falls just after a zero-filled last member still ends in zero blocks.
- **Limits.** 120 s per git command, 600 s for the job, 200 MiB of archive and 200 MiB of summed
  extracted file sizes, 100 000 members. Tar members are extracted through
  `tarfile.data_filter`; no member may lie below an earlier symlink member (a purely lexical rule on names compared
  case- and Unicode-normalisation-folded, as on APFS/HFS+; names with HFS+-ignorable code points
  are refused; filesystem resolution can be defeated past `PATH_MAX`), and duplicate names are refused,
  compared the same folded way. **Limitation:** a repository with paths that differ only in case or
  Unicode normalisation (e.g. Linux's `xt_CONNMARK.h` and `xt_connmark.h`) cannot be deployed,
  even on a Linux worker; the error says the names collide when compared case- and
  normalisation-insensitively. Symlinks are kept as links for discovery to
  refuse by name; device nodes, FIFOs and hard links are refused
  (discovery opens files before it checks their type, so nothing but files, directories and
  symlinks may reach the checkout).
- **Only branches, tags and the server's HEAD deploy (M5c1).** `validate_ref` refuses a fully
  qualified ref outside `refs/heads/` and `refs/tags/` (`refs/pull/*`, `refs/changes/*`,
  `refs/merge-requests/*`, `refs/remotes/*`, ...). Short names are not blocklisted (a branch may be
  called `environments/prod`); the worker is authoritative. It lists
  `ls-remote --refs --heads --tags` for the ref and matches `refs/tags/<name>` then
  `refs/heads/<name>` (or the qualified name) **exactly**, never trusting git's own name
  resolution, which would also try `refs/<name>`, `refs/remotes/<name>`, `refs/refs/heads/<name>`.
  After the fetch, `FETCH_HEAD` must equal the listed object id, otherwise the deploy fails
  ("changed while it was being fetched"), so a ref deleted or replaced between listing and
  fetch cannot fall back to a decoy. `HEAD` is resolved the same way: `ls-remote origin HEAD`
  must list an exact `HEAD` line (its patterns match by suffix, so `refs/remotes/HEAD` is listed
  too and ignored), `FETCH_HEAD` must equal that object id, and an unborn HEAD is refused ("the
  repository's HEAD does not point to a commit; deploy a branch, tag or commit") rather than
  letting git's DWIM fetch `refs/HEAD` or `refs/remotes/HEAD`. It is whatever the server's HEAD
  points to: a branch on every mainstream host, though a server administrator could point it
  elsewhere.
- **SHA deploys need a reachable commit (M5c1).** A full SHA is first checked in a throwaway
  probe repository: `ls-remote --refs --heads --tags` (refused above `DeployLimits.fetch_refs`;
  `refs/pull/*` and `refs/changes/*` do not count, so a busy repository on a code host still
  deploys), then every branch and tag fetched with `--filter=tree:0` (commits and tags only), the
  SHA peeled to a commit and `for-each-ref --contains` required to name a ref (after a best-effort
  `commit-graph write --reachable`, which keeps the check fast at thousands of refs; its failure
  is ignored and its file is not counted against `fetch_bytes`). A tree or blob SHA
  is refused ("does not name a commit" when the probe has the object, otherwise "not reachable").
  Protocol v2 serves any object by id, so without this a commit force-pushed away (or never
  pushed to a branch or tag) would still deploy. The probe is a partial clone, so every probe
  command runs with `git_environment` (`GIT_NO_LAZY_FETCH=1`): looking up an unknown SHA must not
  download it on demand.
  `test_looking_up_an_unreachable_sha_in_the_probe_never_lazily_fetches_it` pins that. A server
  without filter support sends everything, bounded by the fetch limit below.
- **Fetches are bounded (M5c1).** Every `git fetch` and `ls-remote` runs through
  `_run(max_bytes=DeployLimits.fetch_bytes)`: while git runs, the temporary repository's size is
  polled every 0.5 s and the process group is killed past the limit ("repository fetch exceeded
  1 GiB"; default 1 GiB, 10 000 branches and tags); the size is checked again after git exits.
  Polling means the size may overshoot by up to one interval's throughput. Every git command
  run through `_run` (all but `git archive`, which streams to a file under its own
  `checkout_bytes` limit) has its stdout read as it arrives and cut off (process group killed) at
  16 MiB or `max_bytes`, whichever is smaller ("git ls-remote output exceeded 16 MiB"), and
  at most 64 KiB of stderr is kept, so a hostile server cannot grow the worker's memory with
  `ls-remote` output.
- **Proxies and internal CAs are explicit operator settings.** `LAKANA_GIT__HTTPS_PROXY`,
  `LAKANA_GIT__NO_PROXY` and `LAKANA_GIT__CA_BUNDLE` (`lakana_core.config.GitConfig`, validated by
  shape in the shared settings and again by `fetch_commit`: `http(s)://` URL with a host, userinfo
  only as percent-encoded `user:password` — a username alone is refused, because git would ask the
  askpass helper for the proxy password; the CA an absolute path, whose existence and readability
  the worker alone checks at startup, since the server and `migrate` load the same settings
  without its mount) reach git only as `http.proxy`, the single `no_proxy` variable (git has no
  `http.noProxy`; libcurl reads the variable), `http.sslCAInfo` and, for an `https://` proxy,
  `http.proxySSLCAInfo`, for `https` repositories only. The askpass helper answers only git's
  prompts for the repository's own origin and exits 1 for any other (the proxy's), so the
  repository token cannot reach a proxy. The worker's own `HTTPS_PROXY`,
  `ALL_PROXY`, `NO_PROXY` and CA variables are still never inherited. The CA bundle replaces
  trust, it does not disable verification. Proxy credentials are added to the redaction secrets
  (`proxy_secrets`: password, `user:password`, percent-decoded and base64 forms), validation
  errors never echo the value, and the setting is a `SecretStr` (`repr`, `str` and `model_dump`
  hide it) that `DeploySettings` leaves out of its `repr`. **Residual:** the proxy URL is in the
  git process's command-scope config (its environment), like the repository URL. SSH ignores all
  three settings; `ProxyCommand` is unsupported.

### Repository checks (M7 part 2)

`lakana repo host-keys URL` (fetch a host's SSH keys) and `lakana repo test NAME --env ENV`
("Test access") are rows of `repository_probes` that a worker runs
(`lakana_core.projects.probes`, `lakana_worker.repository_probes`); the server only queues and
answers them. Each line below is pinned by a test in `packages/lakana-core/tests/test_repository_probes.py`,
`packages/lakana-worker/tests/test_worker_repository_probes.py` or `test_git_access.py`.

- **No request from the server (T3).** `RepositoryProbeService` writes a row and reads it back; it
  never resolves or connects. A request is refused with `NoWorkerError` (503, naming
  `docker compose up -d worker` and `lakana server start --local`) while no worker that takes
  `all` or `pipeline` work is alive, and the loop runs only on such workers.
- **The host-key scan reaches only addresses it checked (T3).** `scan_host_keys` resolves the name
  once; any address that `is_never_reachable` (loopback, link-local and metadata, multicast,
  reserved, IPv4 inside IPv6) refuses the probe as `refused_address` before `ssh-keyscan` runs.
  Otherwise `ssh-keyscan -T 5 -p PORT -t ed25519,ecdsa,rsa -- ADDRESS` runs on each checked
  address in turn (duplicates once, the name never resolved again) until one offers a key, so a
  dual-stack host answers at its IPv4 address on a worker with no IPv6 route; an argv list, no
  shell, `stdin` closed, an environment of `PATH` and `LC_ALL` only, and one 25 s limit over
  every address (pins: `test_every_address_is_checked_before_any_is_scanned`,
  `test_a_dual_stack_host_is_scanned_at_its_next_address_without_resolving_again`,
  `test_the_addresses_share_one_time_budget`).
- **The access check refuses never-reachable names too (T3, M5),** before git runs, then runs
  `git ls-remote --heads --tags --end-of-options origin` through `_prepared`, the same
  environment, protocol allow-list, `core.sshCommand` (`StrictHostKeyChecking=yes` against the
  repository row's own `ssh_known_hosts`, never a probe's), askpass and redaction as
  `fetch_commit`, with a deadline 15 s inside the 90 s lease. Nothing is fetched. A name the
  worker cannot resolve itself (only its proxy can) is left to git.
- **No injection through the URL (T4).** `ssh_endpoint` runs `validate_repo_url` and then requires
  a port of 1–65535 and an ASCII host of `[a-z0-9.-]` (lower-cased) or a bracketed IPv6 literal:
  `ssh://a,b/r` (a known_hosts line for two hosts), `ssh://*.x/r` (a pattern) and a non-ASCII
  name (which Python's resolver IDNA-encodes and ssh does not) are refused before a row exists,
  and again in the worker. `parse_keyscan` keeps a line only with exactly three fields, a type in
  `KEY_TYPES`, base64 decoded with `validate=True` and a blob that starts with that same type,
  and rewrites the host field to the URL's host (`[host]:port` off port 22); at most 10 keys.
- **Fixed text, never a tool's output (M3, T8).** Every outcome has a fixed sentence with its next
  step: neither ssh-keyscan's output (a non-SSH service's banner) nor git's stderr reaches a
  probe. An access failure Lakana does not recognise is "The check failed; the worker's log has
  the details.", and its stderr, redacted with every form of the credential, goes to the worker's
  log. `host_key_changed` is answered only on ssh's "REMOTE HOST IDENTIFICATION HAS CHANGED"; any
  other host-key failure is `host_key_unknown`. A resolved credential's error (missing or unbound
  secret) is Lakana's own sentence; any other exception is logged by its type only.
- **Private, short-lived results (T8).** `get` answers only the requester (404 for anyone else,
  the same as an unknown id); a person has at most 5 probes queued or running, counted and
  inserted in one transaction behind `requester_lock` (`FOR UPDATE` on the principal's row), so
  parallel requests cannot pass the cap; a request, a read
  and a claim each delete up to 500 probes older than 24 hours. The audit record
  (`REPOSITORY_PROBE_REQUESTED`, T7) holds kind, host, port, repository, environment and the
  probe id, never a credential; the `MANAGE_REPOSITORY` denial is audited by `authorize`. An
  access check also needs `READ_ENVIRONMENT` on its environment (`permits`). No step-up
  (`NO_STEP_UP`): a probe stores no credential, changes nothing and discloses no secret.
- **One run per probe (M2).** A probe is claimed once, by an `UPDATE … WHERE state = 'queued'`
  checked by its row count, and only while it is younger than two minutes; a probe still queued
  then is answered (and stored) `no_worker` by the same kind of conditional update, so a late
  worker cannot take it. A probe whose lease ran out is finished `failed` and never taken again
  (a second run would use the credential again). `finish` records only under the owner's
  unexpired lease.
- **Each stored key is one a person compared (T2, I3).** `repo host-keys --save` writes one line,
  the `ssh-ed25519` key when offered (else the strongest), and prints "Compare this fingerprint
  with your host's published fingerprints before you use the file."; `--type` picks others,
  each named with its fingerprint (`--type` without `--save` is refused). `--save` creates the
  file with `O_EXCL` (an existing one only with `--force`) and `O_NOFOLLOW`, and refuses a
  symbolic link, dangling or not, even with `--force`, before a worker is asked.
  `ssh-keyscan` opens one connection per key type, so a key
  nobody compared could be an on-path attacker's.

**Residuals.** Trust on first use: the server cannot prove a person compared a fingerprint; what
is stored is what the `MANAGE_REPOSITORY` holder sent. The access check, like a deploy, connects
by name, so DNS may answer differently than for its own check or for the host-key scan
(rebinding). A `MANAGE_REPOSITORY` holder learns whether a host and port inside the network
answers SSH (or HTTPS), as a deploy's error already tells them.

## Local mode (M4c)

- **Binds to `127.0.0.1` only.** `lakana server start --local` always passes `LAKANA_HOST=127.0.0.1`
  to `lakana-server`; there is no flag to bind it anywhere else, and `--port` only chooses which
  loopback port.
- **The data directory must be private to the user, not just present.**
  `lakana.cli.local._datadir.prepare_data_dir` refuses to use it if the leaf is a symlink,
  isn't owned by the current user, or is accessible to group or other (mode `& 0o077`) —
  the same rule the SDK's profile file already applies. The *parent* directory is refused
  only if it is other-writable without the sticky bit set; a merely group-writable parent is
  accepted, since that's the normal shape of a user-private-group umask (e.g. Ubuntu's
  default `0002`), not a sign of a shared, hostile directory. **Residual risk:** the
  ownership/mode checks on the leaf directory assume a user-owned parent path; a
  group-writable parent shared with other users on the same account's group is accepted, and
  a TOCTOU window exists between checking the parent's mode and creating the leaf inside it,
  same shape as the profile-directory gap in "SDK credentials at rest" above. Winning it
  needs write access to the parent directory, which already implies significant access to
  this user's account.
- **`master.key` is generated once, mode `0600`, and read back safely.**
  `load_or_create_master_key`/`_read_master_key` open it with `O_NOFOLLOW` and check
  ownership and permission mode via `os.fstat` on that same descriptor before reading —
  no window between the check and the read (TOCTOU) — and validate the contents decode as
  exactly 32 bytes of base64. Creation is atomic: a fresh `O_CREAT | O_EXCL | O_NOFOLLOW`
  temp file at mode `0600` is written, fsynced, and `os.link`ed into place, so two processes
  racing to create it never overwrite each other — the loser reads back the winner's key.
- **Local repositories (M5b).** `lakana server start` sets `LAKANA_REPO_ROOTS` to the resolved home
  directory unless the caller's environment sets it, so any repository under `$HOME` can be
  registered as `kind=local`. Nothing outside it can. As everywhere, the roots are trusted
  content only (gitfiles/alternates can point outside; see the M5b section above).
  The refusal names the setting and the next step (move the project under the home directory;
  the operator edits `LAKANA_REPO_ROOTS`) but never the configured roots or a resolved path:
  a caller without the operator's rights must not learn the server's layout.
  The roots check runs **before** the is-a-directory check, so every path outside the roots gets
  the identical refusal whether or not it exists; the other refusals ("is not a directory", a last
  component of `*`) are reachable only for paths already inside a root. Keep that order: swapping
  it lets a caller probe the server's file system for arbitrary paths.
- **Unsafe paths are refused with exit 3; filesystem errors exit 8, naming the path.** A
  data directory or `master.key` that is a symlink, owned by another user, or accessible by
  group/others is a refusal (exit 3), with the fix in the message (`chmod 700`/`chmod 600`).
  A directory that can't be created or written, a pidfile that turns out to be a directory,
  a transient `EIO`/`EACCES` on the key file — all surface as `CliError` exit 8 naming the
  exact path. Only a `master.key` with corrupt contents or the wrong owner advises deleting
  the data directory: nothing else says "your secrets are unrecoverable", since a transient
  I/O error, or a mode fixable with `chmod`, doesn't mean the key itself is bad.
- **The bootstrap credential is passed once, through the child's environment, and never
  logged.** On first run only, the CLI mints a key id (`secrets.token_hex(8)`) and secret
  (`secrets.token_urlsafe(32)`) and sets `LAKANA_BOOTSTRAP__PAT_KEY_ID`/`_SECRET` in the
  environment passed to `lakana-server` (and, since both children share one constructed
  environment, to `lakana-worker` too, though the worker never reads either variable).
  Environment variables are readable only by processes running as the same user (via
  `/proc/<pid>/environ` on Linux, or the platform equivalent), which is the control this
  relies on. **Accepted, not incidental:** vending the credential to the worker's
  environment as well as the server's, though the worker has no use for it, is accepted
  because in local mode the same local user already administers both processes — there is
  no separate worker operator to keep it from. When the server honours a caller-supplied
  bootstrap credential, it logs only the key id at `DEBUG`, never the token — the caller
  (the CLI) already holds the full value. The server never logs a token at all (#208, below).
  **Later runs never repeat this.** `_child_env` builds the child environment from
  `os.environ` plus explicit overrides; on any run after the first (`key_id`/`secret` both
  `None`), it explicitly pops `LAKANA_BOOTSTRAP__PAT_KEY_ID`/`_SECRET` from that environment, so
  a value inherited from the parent shell can never silently re-bootstrap or leak into a
  later, unrelated run.
- **A first run whose `migrate` fails after creating `lakana.db` is classified as a later run
  on the next `start`, not a repeat of the first.** `first_run = not root.db_path.exists()`
  looks only at whether the SQLite file exists, and `migrate` creates it (empty tables
  aside) before applying any migration, before it can fail. The next `start` therefore
  passes no bootstrap credential — but the database has no admin either, since migration
  never completed — so the server's own lockout recovery (`bootstrap_if_needed`, above) acts
  exactly as it would for any instance found with no active admin: it mints a fresh
  credential and writes it to `<data dir>/bootstrap-token` (`_child_env` sets
  `LAKANA_BOOTSTRAP__TOKEN_FILE` there, inside the 0700 data directory; an inherited value
  wins), never to the log. The CLI itself never sees or prints it, and its own message on this
  path still only tells the user to delete the data directory and start over — a correct
  instruction (the database is otherwise unmigrated and unusable).
- **The `local` profile is saved before `dev` is created.** If `environments.create` then
  fails or is interrupted (e.g. Ctrl-C), the admin token is already on disk. The next run's
  `_later_run_profile_check` notices `dev` is missing and creates it itself, over the REST
  API, printing one line when it does. The check is best-effort: a rejected token or a
  server error prints a warning (never the token) and the instance keeps running. Run by hand, the recovery command is `lakana env create
  dev --storage-root file://<data-dir>/lake/dev` (not `lakana environment create`, which isn't
  a command) — either way the credential is never lost with no way back short of deleting
  the data directory.
- **A later run only ever updates its own previous loopback URL, never someone else's
  profile.** If `--port` changes between runs, `_later_run_profile_check` rewrites the
  `local` profile's URL only when its *current* URL already matches this machine's own
  loopback shape (`http://127.0.0.1:<port>`) — the existing token is kept, nothing else
  changes. A `local` profile pointing anywhere else (a remote server, another data
  directory's instance) is left untouched, with a warning to stderr, rather than silently
  repointed at this run while keeping a now-mismatched token. A **first** run, unlike a
  later one, does overwrite an existing `local` profile unconditionally — it has to save its
  freshly minted credential somewhere named `local` — but if that profile's URL wasn't
  already this machine's own loopback address, a warning names the URL being replaced first,
  so starting a first run against a second `--data-dir` (or after a remote profile was set up
  under the same name) doesn't silently discard another instance's token with no trace.
- **Shutdown never signals a PID read back from a pidfile.** `Supervisor.stop()` sends
  `SIGTERM`/`CTRL_BREAK_EVENT` only to the child handles it holds in memory from `Popen`
  itself, covering `migrate` as well as `server`/`worker` — a Ctrl-C during migration no
  longer leaves that child running, untracked, in its own session; pidfiles are only hints, for
  `lakana server status` and for refusing a `start` over a lock-less older-lakana instance;
  the data-directory lock decides otherwise (a PID is a hint, not proof — the OS may
  have reused it since a previous instance crashed) — nothing in local mode ever calls `os.kill` on a PID recovered from a
  file.
- **Closing the terminal doesn't orphan the children.** `SIGTERM` and, on POSIX, `SIGHUP`
  both get `_raise_keyboard_interrupt` installed for a run's duration (restored on exit),
  taking the same shutdown path as Ctrl-C. `SIGHUP` is left alone if it's already `SIG_IGN`
  — installing over that would defeat `nohup`. `SIGINT` gets `signal.default_int_handler`
  installed explicitly too, so a backgrounded `start` (which inherits `SIGINT` as `SIG_IGN`
  from a non-interactive shell) still stops on `kill -INT`. All three are set to `SIG_IGN`
  for the duration of the final `stop()` call itself, so a second interrupt can't abort
  cleanup partway through and leave an untracked child behind.
- **`GET /readyz` is unauthenticated and reveals check names only.** It answers 200
  `{"status": "ready"}` or 503 `{"status": "not_ready", "failed": [...]}` with `database`,
  `storage` and `worker`; never a host, an environment, an error or a version (the reasons go to
  the server log). It cannot be used to load the database or a storage: one answer is reused for
  `LAKANA_READINESS__CACHE_SECONDS` (at least 1 s), requests during a check wait for that check
  (an `asyncio.Lock`, no thread each), each check runs in one daemon thread with a time limit,
  and a check still running from an earlier request is reported failed instead of started
  again, so a hanging database or storage holds one thread each. No rate limit: past the cache a
  request costs what `/healthz` costs, and a limit would fail a monitor's own probes. The
  storage probe asks about the root (no object read or written), at most the first 5
  environments by name (`lakana_server.readiness`, `lakana_core.readiness`).
- **`GET /metrics` has a token of its own and answers numbers only (#47).** Without `LAKANA_METRICS__TOKEN` the route
  is not registered. The token (at least 32 characters, never with the prefix `lakana_`, never
  the value of another secret setting or of a password in a URL; `settings._secrets_in` finds those by their type, so a new
  secret must be a `SecretStr` or stand in a URL) opens this route alone: `deps.require_metrics_token` compares it in
  constant time and never asks `get_principal`, so no principal's token opens the metrics and the metrics token is
  no credential anywhere else. A refusal is 401 `metrics_token_required` and an `AUTHENTICATION_FAILED` event with
  `credential: metrics`, limited per address in a limiter of its own, so scrapes with an old token cannot use up the
  events of the sign-ins. **The answer holds no word a person chose:** names, help texts and label values are constants
  of `lakana_server.openmetrics.FAMILIES`, and `lakana_core.runs.metrics` maps a stored word to one of them or to
  `unknown`. A new metric keeps that rule, adds no sum of durations (it would tell the exact time of a single query),
  puts every time on the grid of 10 s (`_on_grid`: a rounded age still tells the start when it is read often)
  and is named in `docs/site/reference/metrics.md`, which `test_metrics_doc.py` compares. However often the route is
  asked, a server reads the database once in 10 s, one read at a time, each statement with a time limit on Postgres.
- **The usage records name no person, and say of interactive queries only the worker time (#955, layer 1).**
  `usage_work` and `usage_storage` have no column for a principal, a token or a query (`test_usage.py` pins the columns
  and searches rows, answers and log lines for the person of a real query). The peak, the processor time and the bytes
  of a query are its submitter's alone (`query_service`), and a day's sum over one query would be that query. So
  `UsageMeter.process` drops them before they are added, and `recording._values` writes `None` for `INTERACTIVE`
  whatever it is handed. A new figure of interactive work needs the same question: could an administrator read one
  person's query from it more exactly than from the query list? `usage.reading.read_usage` calls
  `require_principal_admin` before it looks anything up, so the 403 is the same for an environment that exists and one
  that does not. The meter's log lines carry the type of an error, never a name.
- **A process's own figures are limits, not facts, in the usage records (#955).** A Python asset's code runs in the process
  that reports the peak, the processor time and the bytes. `UsageMeter.process` counts them up to what a machine can do
  in the time the worker measured, and every sum stops at `recording.LARGEST` (2^62): in the meter, in the fold and in
  the answer, which add up as doubles. A sum that failed would take every other row of its statement with it, and the
  removal of old days. A new figure goes through `limited`.
- **`GET /healthz` is unauthenticated and reveals only liveness.** It lives outside
  `/api/v1` (not part of the SDK route contract) and returns `{"status": "ok"}` with no
  other information — the same shape the supervisor's own readiness probe and `lakana server
  status` both rely on. Both probes send `trust_env=False`: they always target `127.0.0.1`,
  and `httpx`'s default of honouring `HTTP_PROXY`/`HTTPS_PROXY` would otherwise route a
  loopback probe through a configured proxy, turning a dead or unreachable one into a
  spurious 30 s readiness timeout or `status` failure against a perfectly good local server.
- **An exclusive lock on the data directory decides whether an instance runs.**
  `start` takes a non-blocking exclusive lock on `<data-dir>/lock` (`lakana.cli._filelock`:
  `fcntl.flock` on a `0600`, `O_NOFOLLOW` file; `msvcrt.locking` on Windows, best effort)
  *before* `migrate` and holds it for the supervisor's whole lifetime, releasing it last,
  after the children are stopped and the pidfiles removed. If it is taken, `start` exits 7
  with `Lakana is already running from <data-dir>`, whatever `/healthz` would say, so a slow
  live server is never judged stale and the window during `migrate` is covered. The OS drops
  the lock when the process dies, so a crashed instance never blocks the next `start`. An
  instance started by an older lakana holds no lock, so with the lock free `start` still
  refuses if the recorded server PID is alive *and* answers `/healthz` on the recorded port
  (the same check `status` ORs in); any other leftover pidfiles are stale and are removed.
  Children never inherit the lock descriptor. Pidfiles remain for `lakana server status` and
  that upgrade-time check. `status` reports running if the lock is held (a non-blocking try-acquire, released at once; nothing is created if the
  lock file doesn't exist) **or** a recorded server PID is alive and answers `/healthz` (the
  second branch keeps an instance started before the lock existed visible). Advisory only:
  it stops cooperating `lakana` processes, not a process that ignores the lock; a `status`
  probe holds the lock for microseconds, so a `start` racing exactly that moment can be
  refused spuriously and should be retried.

## Team mode (M4d)

`lakana bundle init` generates a Docker Compose bundle (`docs/site/how-to/deploy-with-compose.md`) for a small
team sharing one instance. Its security posture differs from local mode's in the ways that
matter for an operator deciding where to run it:

- **Postgres and SeaweedFS publish no host ports.** `compose.yaml` gives them no `ports:`
  mapping at all — only the `server` service does, on `${LAKANA_PUBLISHED_ADDRESS}:${LAKANA_PUBLISHED_PORT}`. The
  catalog and object storage are reachable only from other containers on the Compose
  network, never directly from the host or the network beyond it.
- **`.env` (mode `0600`) is the root of trust for the whole deployment**, and stays valid
  until explicitly revoked or rotated: the envelope-encryption master key
  (`LAKANA_SECRETS__MASTER_KEY`), the Postgres password, the SeaweedFS S3 keys, and the
  bootstrap admin credential (`LAKANA_BOOTSTRAP__PAT_KEY_ID`/`_SECRET`) all live there in
  plaintext. Anyone who can read it can decrypt every stored secret, reach the catalog
  database directly, and authenticate as the instance's original admin. See "Revoking the
  bootstrap credential" in `docs/site/how-to/deploy-with-compose.md`.
- **The image runs non-root**, uid 10001 (`Dockerfile`), for the server, every worker,
  `setup` and `egress` alike. The one exception is `launcher`, the only service that mounts the
  Docker socket (root on the host): `user: "0:0"` only to open the socket, whose group varies by
  host, with `network_mode: none`, `cap_drop: [ALL]`, a read-only filesystem, and the base
  interpreter (`python -I -S`, standard library only) for its command and its healthcheck, so no
  `.pth` file of a dependency runs next to the socket. The workers reach it through the
  `launcher-socket` volume and never mount the Docker socket; `test_deploy_init.py` pins both.
  The launcher also mounts the host's `/sys/fs/cgroup` read-only at `/host/cgroup`
  (`LAKANA_LAUNCHER__CGROUP_ROOT`) to read `memory.peak` and `cpu.stat` of the containers it
  started (#282). That adds no privilege beyond the socket, which already reaches the whole host;
  the read-only mount grants no write, but it exposes the host's whole cgroup tree: only the
  launcher's code limits what it reads. `launcher/cgroup.py` builds a path only
  from a container id that matches `^[0-9a-f]{64}$`, reads at most 4 KiB of two files, and
  imports the standard library only; a figure it cannot read is unknown, never an error.
- **The server binds to `127.0.0.1` by default.** `lakana bundle init`'s `--bind` defaults to
  loopback; exposing it on the network (a specific address, or the `0.0.0.0`/`::` wildcard)
  triggers a plain-HTTP warning, since Lakana itself does not terminate TLS.
- **TLS comes from the operator's own reverse proxy**, put in front of the server and paired
  with `--public-url` — Lakana is not designed to be exposed directly to the network without
  one.
- **`setup` goes through the REST API only.** The one-shot `setup` service creates `dev`,
  its storage secret, and the binding between them using only the SDK against the running
  server's public API (the bootstrap admin token and the SeaweedFS S3 keys, both from
  `.env`) — it holds no direct database or storage credential of its own, consistent with
  "The REST API is the only way in" above.
- **The image is public.** `ghcr.io/lakana-labs/lakana` needs no login to pull. Its package visibility
  is a setting of the GitHub package, not of the repository: check it when the image name changes.
- **Worker shutdown (closed by M5c3b).** `SIGTERM` stops claiming; a running task run is
  released after `LAKANA_RUN__DRAIN_GRACE_SECONDS` (the bundle waits 45 s before `SIGKILL`), and a
  task whose worker dies is reclaimed with its write run failed. The ad-hoc queries and deploys of
  a worker that dies (`SIGKILL`, power loss) are ended by the scheduler's sweep after about a
  lease, `FAILED` with the cause `worker_lost`; a write that had already committed ends
  `SUCCEEDED`. Nothing stays `RUNNING` for ever. A venv build in progress is stopped once the
  drain grace has run out (#291).
- **SeaweedFS's internal HTTP APIs are unreachable from the worker (#14), by network isolation.**
  The worker runs user SQL with DuckDB's `httpfs` (since allow-list mode, a query process opens
  only the URL prefixes of the tables it reads, but follows a redirect and lets a literal `..`
  reach the same host; see "Allow-list mode"), and SeaweedFS's
  master (9333), volume (8080) and filer HTTP APIs need no credentials, so anything the worker
  can reach would be a way around credential scoping. Chosen: `weed server` (master, volume,
  filer; `-disableHttp` too) runs as `seaweedfs-core` on `seaweed-internal` (`internal: true`),
  which only SeaweedFS's services share. `seaweedfs` is a separate `weed s3` container, the one
  service on both that network and `default`, listening on 8333 plus gRPC 18333 (`-port.iceberg=0
  -port.lance=0` turn its other HTTP ports off). `server`, every worker and `setup` are on
  `default`, so S3 with the keys, and the residual 18333, are all they can reach. One container cannot be
  split by port, which is why the gateway is its own container and not `weed server -s3`.
  JWT signing was not chosen: network isolation needs no key distribution, and a signing key
  would have to stay out of the worker anyway. Asserted by
  `test_seaweedfs_internal_apis_are_unreachable_from_the_worker` (compose structure) and by a
  check run inside the worker in `scripts/compose_smoke_test.sh` (CI). **Not protected:** the gateway's gRPC port 18333 (it includes IAM) cannot be turned off and has no authentication. It is reachable from the default network, so from code in the worker: user SQL cannot reach it, because DuckDB's HTTP filesystem cannot speak gRPC, but a Python task under `LocalProcessRunner`, which runs as trusted code in the worker, could remove the storage identity and make storage unavailable until a restart. Under `DockerRunner` a task's network holds only the server (and, for a task with connections, the egress proxy and the task's relay) and a build's only the egress proxy; the proxy and the relay refuse the networks they are attached to, so neither reaches SeaweedFS's port 18333. The isolation relies on Docker's own network isolation (the default); a daemon with `iptables: false`, Podman or rootless setups may not provide it. The S3
  keys, held by the worker as before, give full bucket access (per-environment scoping is the
  presigned-URL path above); anyone with Docker access to the host reaches everything. Any change
  that joins a worker or server to `seaweed-internal`, or publishes a port of `seaweedfs-core`,
  reopens #14 and fails that test.

## Upgrading a bundle (`lakana bundle upgrade`)

The command runs on the bundle's host with the rights of a person who may use Docker, which is root on
that host. No service gained a right for it: nothing in the server, the workers or the launcher can start
or steer an upgrade, and there is no setting or route for it.

- **The rule about the database:** the old release never runs on a database the new one has touched. The command
  goes back by itself only while `alembic_version` is what it was before and no container of the new
  release's server or workers exists. This is enough because a migration run is one transaction on PostgreSQL. Before it
  looks, it ends a `migrate` container that may still run and waits until its connections are gone.
  `test_bundle_upgrade.py` kills the command at every call and every written file, and runs it again.
- **Whose directory it is:** what `compose.yaml` says, Docker does as root. So the bundle's directory, `.env`,
  `compose.yaml` and `.lakana-upgrade/` must belong to the person who runs the command, and none may be a link or (the
  directories) writable by everybody. Files are created with `O_EXCL` and `O_NOFOLLOW` in `.lakana-upgrade/`
  (`0700`) and renamed into place. A group that may write in the directory is trusted.
- **What it runs:** fixed argument lists, no shell. From outside come only a project name and container ids, both checked by
  pattern, paths, and image names as Compose itself reads them. The variables of the shell that change a bundle
  (`LAKANA_*`, `POSTGRES_*`, `COMPOSE_*`) are not passed on, and are refused when they would change it.
- **Secrets:** `docker compose config` answers with every secret; it stays in memory. No secret is an
  argument. Output of Docker and of containers is shown without the values of secret settings and with control
  characters escaped; when Compose cannot read `.env`, its message is not shown at all, since it
  may quote the file. The lines of `compose.yaml` that a merge changed are counted, not shown. `state.json` holds
  none. The backup and the kept files hold all of them (`0600` in `0700`).
- **The images** (`_verify.py`): signed by `release.yml` on `main` for exactly this digest, checked by cosign. It gets no
  volume, no socket and no capability, and runs as a user without rights in a container that is thrown away; the
  statement is copied into it before it starts (cosign reads the file twice, so standard input does not do). There is no
  `no-new-privileges`: Docker from the snap store cannot start a program with it, and the image holds one program
  and nothing with a setuid bit. The statement does not name the release, so an older, genuine image under
  a new tag would pass: the version is read inside the Lakana image, and the task images, which hold none, must
  come from the same commit. Between the check and the use an image is known by its id: before each step that starts
  something of the new release (`check-upgrade`, also in a dry run, `migrate` and the start), every name must still
  mean the id that was checked. No start may fetch or build an image, whatever a `pull_policy` in the bundle says:
  `Compose` in `_docker.py` adds `--pull never` to every `docker run` and `--pull never --no-build` to every `up`.
  `docker compose run` has no such option before Compose 5, so there `no-pull.yaml`, the command's own file with
  `pull_policy: never`, comes last. When an upgrade that was cut off goes on and an image is gone or another one, it is
  downloaded and verified again. Every service of Lakana and every task image must also still **name** a checked image,
  looked up before `migrate` and before the start, and before anything starts when an upgrade goes on: an edit of the
  override file meanwhile cannot bring in another one. Who can replace an image on the host in the moment between is already root there.
- **Not verified** is never silent: `--skip-verification` alone allows it, `--yes` does not imply it, the
  warning comes on every run that uses such images, also the one that ends an upgrade begun with it, and the
  report says `verified: false`.
- **Never verified:** the images of PostgreSQL, SeaweedFS and other services that are not Lakana's; when one of them is
  another than at the start of an upgrade that goes on, the command says so. And the old release: when its images were
  cleaned away before the command goes back, it downloads them again by their tag, as Docker would at any start, and
  says that nobody verifies them. A way back must not depend on GitHub.
- **A command cut off with `kill -9`** leaves its `docker compose run` behind, which could start the migration after the
  next run had found the database unchanged. So every Docker command inherits the upgrade's lock (`try_lock` in
  `_filelock.py`): the next run is refused until the last of them has ended.
  Native Windows, which is not supported, has no such lock. Docker itself may still start a container it made for a
  client that is dead, so every `docker compose run migrate` container of the project is removed, running or not,
  before the database is judged.
- **A service Compose does not list** (behind a profile that is off, say) would be started by `docker compose run`
  all the same, with an image nobody looked at. So the command refuses when `server`, `migrate`, `launcher` or a
  Lakana service it started with is not listed.
- **Sessions it ends:** when the command goes on after a cut, it ends its own `pg_dump`, known by its application name
  `lakana-bundle-upgrade`, and no other.
- **Edits meanwhile:** `.env`, `compose.yaml` and the override file are read once at the start. After the questions and
  again before the switch they must still be the same, else the upgrade stops and goes back; a merged
  `compose.yaml` is read and checked again after the questions. So a hardening line or a new credential is never
  overwritten in silence. An edit in the moment between the last look and the rename is not noticed.

## Access as code (#46)

- **Authorization first.** `AccessService.export` and `plan` call `authorize_admin_only` for
  `MANAGE_GRANT` first (the instance `ADMIN` role, a PAT: a task or CI token is refused because
  their scopes narrow every check), then `MANAGE_POLICY` and `MANAGE_PRINCIPAL`, before the text
  is read. `test_admin_only_call_sites` lists both methods. The routes
  (`api/platform/access_file.py`) add nothing of their own and call only the service.
- **No side channel.** The CLI and the SDK reach it through `GET /api/v1/access/export` and
  `POST /api/v1/access/plan`; the CLI reads the file and checks 1 MiB before sending, nothing
  else. The file is parsed on the server (`parse_access_file`), where the size, entry and
  problem limits hold whatever client sent it. The REST body field has no `max_length`: core
  refuses an oversized file naming the limit, and the request-body limit (413) bounds the
  request.
- **Plan reads, never writes.** `plan` reads the live access and the tables' current column
  names (`CatalogService.policy_fields`, authorized as MANAGE_POLICY) and writes nothing, not
  even an audit event beyond the authorization record every route has.
- **Untrusted text.** File names and every name in the file are echoed in problems; the CLI
  prints them through `_output.safe_text`/`inline`, so a control character in a name cannot
  rewrite the terminal. `file_name` is validated as a base name (no `/`, `\`, control
  character) before it appears in a message.
- **Strict YAML.** No anchors, aliases, merge keys, tags or duplicate keys; `on`, `no`, `off`,
  `yes` are text (YAML 1.2 booleans). Each of the first four would hide what a file grants from
  its reviewer or expand the file's size beyond what the limit counts.
- **Apply and status authorize like export and plan.** `AccessService.apply` and `status` call
  `authorize_admin_only` for `MANAGE_GRANT` first; `apply` then requires `MANAGE_POLICY`,
  `MANAGE_PRINCIPAL`, `MANAGE_GROUP` and `MANAGE_TOKEN` through `_authorize`, so no service call
  inside the transaction can be denied half-way. A CI token and a task token get 403 on all four
  routes (`test_a_ci_token_is_refused_on_the_access_routes`,
  `test_a_task_token_is_refused_on_the_access_routes`). A CI job therefore applies with an
  administrator's personal token stored as a secret; the stricter pattern is CI running only
  `plan` and an administrator applying after the merge. A CI-token apply is a later option
  (#455).
- **Apply is atomic and compares, never trusts.** It takes the exclusive access lock, plans again
  inside the lock and compares the fingerprint of that plan with the caller's (409 when they
  differ, before any change). Every change then runs in one transaction through the services
  with `ACCESS_APPLY_KEY` set, and the single `ACCESS_APPLIED` event carries the apply id that
  links each change's own event. Any error rolls the whole transaction back, so no half-applied
  state is committed; a denial is audited after the rollback. Two checks keep the caller from
  ending its own access part-way: a file that removes the applying service account is a plan
  problem (422), and a file whose last remaining ADMIN path for the caller is a group whose
  grant and membership both go is refused with 409 "apply in two steps".
  The SDK sends the request with `retry=False`, so a lost answer never becomes a second apply.
- **The fingerprint binds the file.** It hashes the file's `file_sha256` as well as the live access
  and the managed-scope records, so a fingerprint planned for file A never applies file B.
- **The managed scopes, for a policy manager (M7 parts 7 and 8).** `GET
  /api/v1/access/managed-scopes` (`AccessService.managed_scopes`) answers each managed scope's
  name, file name and apply time to whoever holds `MANAGE_POLICY` on the instance; a task or
  CI token is refused. A write's 409 in that scope names the scope and the apply time; this
  route also names the file that manages it, which the 409 does not, so a policy manager learns
  which file to change. No hash, commit, applier or override. It is listed in `_EXEMPT` of
  `test_admin_only_call_sites` with that reason. `whoami.manage_policy`
  (`GrantService.may_manage_policies`) is about the caller only, asked with `permits`, records
  nothing, and is false for a task or CI token.
- **The interface keeps the exported text nowhere and never overrides.** Download access file
  sends `GET /access/export` and puts the answer into one `Blob` for the save; the text is never
  React state, storage, the address or a log (`the exported text is kept nowhere`, and the e2e
  `download by keyboard`). The saved name is the managed file's base name without folder parts
  or invisible characters (`fileName`). No request of the interface carries `override_managed`
  or `override_reason`; a managed scope's page shows the CLI command for an emergency.
- **The CLI confirms, the server decides.** `lakana access apply` without `--plan-fingerprint`
  plans, prints and asks (`--yes` skips the question; no terminal and no `--yes` is refused
  before anything is sent). The confirmation is a convenience: the authority is the fingerprint
  the server compares, so a client that skips the question changes nothing a caller could not
  already do with the REST route.

## Mutation testing

- **Mutation testing runs weekly.** `.github/workflows/mutation.yml` runs on schedule (Monday 03:00 UTC) and on `workflow_dispatch`. A survivor in the mutation targets (`scripts/check_mutants.py`) must be addressed by either: (1) writing a test that kills it, or (2) recording it as a confirmed equivalent mutation and updating the exit-run totals in `docs/security/mutation-testing.md`. `scripts/check_mutants.py` is the gate; any survivor left unresolved fails CI.

## Process

Every PR runs bandit, gitleaks, pip-audit, npm audit and osv-scanner (over the npm locks of `ui/`
and `tools/jscpd`), and the license check (`security.yml`). gitleaks uses its default rules plus the
allowlist in `.gitleaks.toml`, which may hold only exact literals — test-fixture token values, or a
specific code line the generic-api-key rule misreads (e.g. `token=token, …` in `lakana login`) —
never a pattern broad enough to hide a real credential. Prefer fixture tokens that don't trip the
rules at all; allowlist one only when the test needs its shape (e.g. the SDK's masking tests, which
need a secret with underscores and dashes). gitleaks scans every commit in a PR, so a false positive
in any earlier commit needs an allowlist entry even after the line has changed. Scope such an entry
to the commits that carry the line (an `[[allowlists]]` table with `condition = "AND"`, `commits`
and `regexes`): a global line entry for a fake key header also hides a real key written right after
it, because the private-key rule's match runs on to the next key's header. The `secrets` job runs
the gitleaks command line (MIT) from one pinned release whose SHA-256 is checked, not the gitleaks
GitHub Action, which needs a paid licence key for a repository owned by an organisation; raise the
version and the checksum together from the release's checksums file. Any feature touching auth,
policy, secrets, or the query path should also get a `/security-review` pass before merge. Semgrep
runs weekly (`security-deep.yml`; it leaves out `ui/scripts/lint-fixtures`, the deliberate
violations `lint-ban.test.ts` lints); CodeQL (`codeql.yml`) runs on every pull request, every push
to `main` and weekly; both upload SARIF to code scanning. OpenSSF Scorecard (`scorecard.yml`) runs
on every push to `main`, weekly and on a branch-protection change, and publishes its score for the
README badge; read the results at <https://scorecard.dev/viewer/?uri=github.com/lakana-labs/lakana>.

**GitHub secret scanning skips one file, the vendored gitleaks rules.**
`packages/lakana-core/src/lakana_core/projects/gitleaks/gitleaks.toml` is gitleaks' default
configuration of one release, unchanged (`GITLEAKS_SHA256` pins it; see "Credentials in project
files"). The allowlist of its `gcp-api-key` rule lists sixteen public example keys, and GitHub
read them as live `google_api_key` secrets (alerts 1 to 16, false positives).
`.github/secret_scanning.yml` lists the file under `paths-ignore` so that a refresh of the file does
not raise them again. Ignore nothing else: a path in that file is not scanned for any secret.

**An npm advisory may be let through only for a dev dependency, until a date, tracked by an
issue.** The `npm audit` job runs `scripts/npm_audit.py ui tools/jscpd`, which runs
`npm audit --json` in each directory and fails on every advisory (severity `low` and above) except
one listed in `scripts/npm-audit-allowlist.toml`. Each `[[advisory]]` entry names the GHSA id, the
package, the reason, the tracking issue and an `until` date, and the script fails when an entry's
`until` has come (from that day on, as osv-scanner's `ignoreUntil`), when its package appears
anywhere in the production tree (`npm ls --package-lock-only --omit=dev --all`, any version), and
when no audited lock reports it any more, so the entry goes when the fix lands. osv-scanner, which
reads the `osv-scanner.toml` next to each lock it scans, ignores the same advisory with
`[[IgnoredVulns]]`, the same `ignoreUntil` and a reason naming the issue;
`scripts/tests/test_npm_audit.py` keeps the two lists equal. The job's probe also requires the
script to fail on lodash 4.17.20 with `ui/` audited beside it, so the allowlist swallows nothing
else. Add an entry only on the maintainer's decision, with a tracking issue that says why it is
acceptable. None is listed at present: the first, GHSA-fc5q-39xc-vjpf in `picomatch` (dev tooling
of `ui/`, #709), went when GitHub withdrew the advisory on 2026-11-18.

### Image scan

`security-deep.yml` also builds the server image (`Dockerfile`) and the four task images
(`Dockerfile.task`, job `trivy-task`) as the release does and runs Trivy over them every Monday (HIGH and CRITICAL, `ignore-unfixed`): a fixed vulnerability in any
layer fails the run. Fix it at the root, strictest first:

- **Debian packages:** Dependabot's weekly `docker` update moves the `python:*-slim` digests in
  `Dockerfile` and `Dockerfile.task` (both images pin the same 3.14 digest; a test keeps them
  equal). The `docker` entry exempts `python` from Dependabot's default three-day cooldown (Docker
  Hub re-pushes the `-slim` tags every few days, so the cooldown skipped them for weeks, #516) and
  ignores its minor and major updates: the four `python` stages of `Dockerfile.task` are one
  dependency to Dependabot, and a minor bump rewrote all four to the newest (PR 575). A Python minor
  upgrade is its own pull request. When Debian publishes a fix after the newest digest, both images
  upgrade exactly that package (`apt-get install --only-upgrade <package>`, never a blanket `apt-get
  upgrade`) and the build checks the version with `dpkg --compare-versions`, so a stale mirror fails
  the build rather than the scan. `_DEBIAN_FIXES` in `packages/lakana/tests/test_dockerfile.py`
  lists them; drop an entry, its two lines and their comments once a digest bump carries the fix.
  None is listed since 2026-12-22: the digests of that day carry the fixes of `zlib1g`
  (CVE-2026-85091, CVE-2026-76844) and `libzstd1` (CVE-2026-124851).
- **A stale digest, before any CVE:** the same weekly run's `base-digests` job
  (`scripts/check_base_digests.py`) asks Docker Hub and ghcr.io where each tag pinned in
  `Dockerfile` and `Dockerfile.task` points today. A pin on the tag's current digest passes however
  old; a pin behind its tag fails once its own image (the linux/amd64 config's `created`) is over
  three weeks old (`MAX_AGE`), which means Dependabot's weekly update missed at least a week, and
  a registry that cannot answer fails it too. Find out why in Dependabot's log for the `docker`
  ecosystem (Insights, Dependency graph, Dependabot) and fix the configuration; meanwhile raise the
  digest by hand (`docker buildx imagetools inspect python:<tag>`), every stage of the tag in both
  files.
- **Python packages:** a finding under a `.dist-info/METADATA` path is one of ours: raise it in
  `uv.lock`. A finding under the target `Python` with no path comes from an SBOM file in the
  image (the run warns "Third-party SBOM may lead to inaccurate vulnerability detection"):
  find the file (`find / -name '*.cdx.json' -o -name '*.spdx.json' -o -path '*/sboms/*'`)
  before deciding. Since 2026-11-08 the server image has no pip at all: the base image's
  `/usr/local` pip vendored msgpack, urllib3 and setuptools, listed in
  `pip/_vendor/bom.cdx.json`, and they lagged their fixes. The Python assets' venvs are uv's,
  so the final stage uninstalls pip, deletes `ensurepip/_bundled` and fails the build if
  `import pip` still works. The task images do the same since #515 (a test in
  `test_dockerfile.py` keeps the step): they also uninstall `setuptools` and `wheel`, because
  python:3.11's base ships setuptools 79.0.1, which vendors jaraco.context 5.3.0 and wheel 0.45.1
  (CVE-2026-23949, CVE-2026-24049, HIGH, fixed). A second job, `trivy-task`, builds and scans the
  four task images (3.11 to 3.14) with the same rules. Ignore a finding (`.trivyignore`,
  with the file, the reason and a review date per entry) only when the code it names is not in
  the image or cannot be reached; there is no such entry today.

A failed scheduled run of `security-deep.yml` (and of `canary.yml`, `codeql.yml`, `fuzz.yml` and
`scorecard.yml`) opens an issue `Scheduled run failed: <workflow>` labelled `type:security` and
assigned to the maintainer, or comments on the one still open (`scheduled-failure.yml`,
`docs/agent/testing.md`). Close it once a scheduled run passes again.

### Fuzzing

ClusterFuzzLite (`.clusterfuzzlite/`, `.github/workflows/fuzz.yml`) runs three Atheris harnesses
(`fuzz/*_fuzzer.py`), each over one parser that takes untrusted text:

- `query_guard`: `check_blacklist`, then `extract_table_refs` and `extract_lineage`, then
  `rewrite_query` with a source for every table (a plain read, one with a row filter and a column
  mask, an empty one), as the query path calls them;
- `project_files`: an asset file's `/* lakana */` front-matter and `lakana.yaml`;
- `access_file`: the access file (#46).

What each checks is in `fuzz/targets.py`: the parser accepts the text or refuses it with an
expected exception, and nothing else. `_fail_closed` turns any exception but its own list into a
refusal, which would hide a bug, so the harness calls the functions under it. Its refusals are
narrower than that list (`GUARD_REFUSALS`): `LakanaError`, `ParseError` and `TokenError`; a
`SqlTooComplexError` (the step limit); any other `RecursionError` only when parsing the text alone raises it too (the parser's nesting limit, not a
walker's; that parse runs `PARSE_HEADROOM` frames short of the limit, since the target's own parses
sit a few frames deeper and a text at the edge once read as a crash, #733), and a `MemoryError` never. For the two file parsers it is `ValidationError`. A test
(`scripts/tests/test_fuzz.py`) reads `_fail_closed`'s list from its source and compares it with
`FAIL_CLOSED_PASSES`, and runs every seed on every pull request. The guard's seeds are the statements of its own tests
that earlier guard-fuzzing runs collected, one per sequence of token types
(`fuzz/seeds/*.json`; `fuzz/seed_corpus.py` writes them out).

A pull request from a branch of this repository that changes a module the harnesses load is
fuzzed for about five minutes by ClusterFuzzLite's `run_fuzzers` (the path filter in `fuzz.yml`;
the test fails when a module the seeds load is missing from it). Every night `main` is fuzzed for
an hour, 20 minutes per fuzzer, and each corpus is then pruned to the inputs that add coverage
(`.clusterfuzzlite/nightly.sh`, which runs ClusterFuzzLite's build in the pinned `base-runner`
image as `run_fuzzer` does). **The runner must match the builder.** The fuzzers are PyInstaller
packages that bundle the builder's libstdc++, which needs a glibc as new as the builder's: a
runner on Ubuntu 20.04 against a builder on 24.04 killed every fuzzer at start-up from 5 Dec 2026
(#895), while pull-request runs passed on the action's own matching runner. So the runner's pin is
the one `FROM` line of `.clusterfuzzlite/Dockerfile.runner` (never built; the workflow reads the
line and passes it to `nightly.sh`), next to the builder's `Dockerfile`: Dependabot's docker
ecosystem reads both and bumps them in one `fuzz-images` pull request
(`test_the_runner_is_bumped_with_the_builder`). `nightly.sh` tells a fuzzer that exited non-zero
and wrote no crash input in this run (it did not start) from a crash, also when an earlier run left
its files in the directory, and only a crash claims its input is in
the artifact.

**The corpus is kept with `actions/cache`, never with ClusterFuzzLite's filestore.** The nightly
job restores the newest `fuzz-corpus-*` cache into `cifuzz-corpus/<fuzzer>`, fuzzes from it and
saves the result under a new key; a pull request's job restores the same cache read-only into the
directory `run_fuzzers` fuzzes from, and never saves one. A cache written on `main` is readable by
`main` and by pull requests, and nothing a pull request runs can write into `main`'s scope, so a
pull request cannot change the corpus `main` fuzzes from. The nightly job saves only after its
restore hit, or when `main` has no `fuzz-corpus-*` entry yet (one `gh cache list` request, the
only use of its token and of its `actions: read`): after a miss with an entry there (the cache
service failed, or the entry was evicted) it warns and keeps the old corpus, since a corpus grown
from the seeds alone would otherwise become the newest and every later night would start from it.
No ClusterFuzzLite action gets a token, because the GitHub Actions filestore is unsafe here twice
over:

- to find a corpus it pages through every artifact of the repository with the job's token, and
  when it finds none it keeps paging until the rate limit is spent. The repository's other
  workflows share that limit: one pull-request run made about 5,000 requests in 21 minutes;
- it takes the newest artifact of the corpus's name from any branch or workflow and unpacks it with
  `tarfile.extractall`. The fuzzers run where `ACTIONS_RUNTIME_TOKEN` is, so a pull request's
  harness code could have uploaded one, and the nightly run on `main` would have unpacked it.

Without a token its own corpus lookup fails at once (a 401 in the log, expected) and leaves the
restored corpus in place. Its `run_fuzzers` deletes the corpus after a batch or pruning run, which
is why the nightly job does not use it. **A pull request from a fork is not fuzzed**: its harness
code would still run where `ACTIONS_RUNTIME_TOKEN` is. Its change is fuzzed by the nightly run
once it is merged. The nightly job runs only on `main`, also when started by hand. **A crash fails the run** and its input is
uploaded as the artifact `fuzz-crash-pull-request` or `fuzz-crash-nightly`. Reproduce it with
`uv run --group fuzz python -m fuzz.<name>_fuzzer <crash file>` (Atheris has wheels only for
CPython 3.12 to 3.14 on x86-64 Linux), then fix the parser, not the harness, and add the input
to the parser's tests. A failed nightly run opens an issue like the other scheduled security
workflows. Atheris comes from the builder image in CI and from the `fuzz` dependency group locally;
nothing else depends on it.
