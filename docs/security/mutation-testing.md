# Mutation testing: authorization and policy

The M3 epic's exit criterion is "mutation testing on `authz/` and `policy/`." Coverage alone
can't prove a permission check actually denies — a test suite can execute every line of
`GrantAuthorization.authorize` and still never assert that a wrong principal, action, or
securable is refused. Mutation testing closes that gap: [mutmut](https://mutmut.readthedocs.io/)
(`3.8.0`, BSD-3-Clause — confirmed via `scripts/check_licenses.py`) rewrites the target code
one small change at a time (a comparison flipped, an argument replaced with `None`, a
message dropped) and reruns `lakana-core`'s unit tests against each mutant. A mutant that
still passes every test — a *survivor* — is a change in behavior the test suite cannot see.

## Targets

- `packages/lakana-core/src/lakana_core/grants/authorization.py` — `GrantAuthorization`, the
  real grant-resolution algorithm `authorize()`/`permits()` implement.
- `packages/lakana-core/src/lakana_core/policy/` — the row-filter/column-mask expression
  validator, the policy resolver, and the two CRUD services.
- `packages/lakana-core/src/lakana_core/audit/authorization.py` — `AuditingAuthorization`, the
  wrapper that records `AUTHORIZATION_DENIED` audit events.
- `packages/lakana-core/src/lakana_core/catalog/external_location.py` — the `EXTERNAL`-table
  `location_pattern` parser, `claims_overlap`, and `check_claim_free`.

The runner is `lakana-core`'s existing unit test suite (`pytest -m 'not integration'`) — no
separate mutation-specific tests. Tests marked `source_scan` are left out: they check the
source itself, and mutmut's copy holds only lakana-core, with a method added for every mutant. A mutant is killed exactly when some existing (or,
usually, newly added) unit test fails against it.

## Running locally

```bash
ln -s ../docs packages/docs             # for the tests that quote a page; remove it afterwards
cd packages/lakana-core
uv run mutmut run --max-children 16   # match this to your machine's core count
uv run mutmut results
uv run mutmut show <key>              # inspect one survivor's diff
uv run mutmut run <key>               # re-run just that one mutant after a fix
```

Check that every non-killed mutant is either fixed or recorded as equivalent below, and
that every target still has mutants at all:

```bash
uv run mutmut results --all true | uv run python ../../scripts/check_mutants.py ../../docs/security/mutation-testing.md
```

`scripts/check_mutants.py` parses `mutmut results`' `<key>: <status>` lines. It treats
every status other than `killed`/`skipped` as needing a record and exits `1` — listing the
missing keys — if any survivor's key isn't a table row below. It also fails closed if any
of the four targets (`lakana_core.grants.authorization`, `lakana_core.policy`,
`lakana_core.audit.authorization`, `lakana_core.catalog.external_location`) has *no* mutant
keys at all in the input — a missing `.meta` file, a crashed `mutmut run`, or an
`only_mutate` glob that stopped matching after a rename would otherwise report nothing
wrong and pass vacuously. That check needs `--all true` (not plain `mutmut results`, which
lists survivors only): a target mutmut ran and fully killed must still show up as covered,
which only a killed-inclusive listing can tell apart from a target mutmut never touched.

`mutants/` (mutmut's working copy of the source tree) is git-ignored and never committed.
It also collides with pytest's normal collection if left in place (`import file mismatch`,
since `mutants/tests/*.py` and `tests/*.py` share basenames) — remove it (`rm -rf mutants`)
before running the ordinary test suite again.

## Policy

Every mutant `mutmut results` reports as anything other than `killed` or `skipped` must be
either:

- **killed**, by adding or strengthening a unit test until `mutmut run <key>` reports
  `killed` — the default, and the expected outcome for the overwhelming majority of
  survivors; or
- **recorded as equivalent** below, with the mutant's key, the mutation, and a one-sentence
  reason no input can ever distinguish the mutant's behavior from the original. A cosmetic
  string mutation of an error *message* is not equivalent if some test pins that message —
  pinning the message is preferred over recording it. This applies even when the mutated
  value doesn't change *which branch runs* — `expressions.validate_restricted_expression`
  interpolates its `kind` parameter directly into the error message
  (`f"... is not a valid {kind} expression: ..."`), so a mutation to `kind` is killable by
  pinning that message even though `kind`'s only *behavioral* effect is the `kind == "mask"`
  comparison a non-`"mask"` mutant leaves unchanged.

  The one exception is a mutant that changes only the letter case of a message or adds marks
  around a part of it. It may be recorded with that reason when the part is advice or a log line
  that no test should hold fixed word for word; what the message must name is pinned.

`scripts/check_mutants.py` is the gate that enforces this in CI (`.github/workflows/mutation.yml`,
weekly). Mutant *keys* are generated by mutmut in the order it walks the AST, so a code
change to a target file renumbers them — the workflow's next scheduled run may then report
new, unrecorded keys even with no behavior change. That's by design: it forces a
re-triage of the actual current mutants rather than trusting stale key numbers, and is why
this is a scheduled job rather than a per-PR gate (it's too slow for that regardless).

## Exit-run summary

2026-12-27, on top of commit `1895a0b`, with `uv run mutmut run --max-children 4` followed by
`uv run mutmut results --all true`.

| | Count |
|---|---|
| Total mutants | 4218 |
| Killed | 4109 |
| Recorded (below) | 109 |
| **Killed or accounted for** | **4218 / 4218** |

`pyproject.toml` sets `tmp_path_retention_policy=all` for these runs. With `none`, a pytest that
starts removes the temporary directories of those that run beside it, their tests fail for a
missing directory, and mutants count as killed that no test noticed. If a run suddenly kills a
recorded mutant such as `cast(None, parsed)`, look for that first.

## Recorded mutants

| Mutant | Mutation | Why no test tells them apart |
|---|---|---|
| `lakana_core.audit.authorization.x_flush_suppressed__mutmut_60` | `"%d principals; those of %d principals were not written (at most %d principals and "` → `"XX%d principals; those of %d principals were not written (at most %d principals and XX"` | Changes only letter case or adds marks in the wording of a log line; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.audit.authorization.x_flush_suppressed__mutmut_62` | `"%.0f s). The process log names each denial.",` → `"XX%.0f s). The process log names each denial.XX",` | Changes only letter case or adds marks in the wording of a log line; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.audit.authorization.x_flush_suppressed__mutmut_63` | `"%.0f s). The process log names each denial.",` → `"%.0f s). the process log names each denial.",` | Changes only letter case or adds marks in the wording of a log line; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.audit.authorization.x_flush_suppressed__mutmut_64` | `"%.0f s). The process log names each denial.",` → `"%.0F S). THE PROCESS LOG NAMES EACH DENIAL.",` | Changes only letter case or adds marks in the wording of a log line; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.catalog.external_location.x_claims_overlap__mutmut_12` | `shorter, longer = (a_parts, b_parts) if len(a_parts) <= len(b_parts) else (b_parts, a_parts)` → `shorter, longer = (a_parts, b_parts) if len(a_parts) < len(b_parts) else (b_parts, a_parts)` | The two differ only for lists of equal length, where the slice comparison is a comparison of the whole lists and list equality is symmetric. |
| `lakana_core.catalog.external_location.x_external_claims__mutmut_9` | `.join(Namespace, Table.namespace_id == Namespace.id)` → `.join(Namespace, None)` | Without a condition SQLAlchemy joins on the only foreign key between the two tables, `Table.namespace_id`, which is the same condition. |
| `lakana_core.catalog.external_location.x_external_claims__mutmut_11` | `.join(Namespace, Table.namespace_id == Namespace.id)` → `.join(Namespace, )` | Without a condition SQLAlchemy joins on the only foreign key between the two tables, `Table.namespace_id`, which is the same condition. |
| `lakana_core.grants.authorization.x__table_parts__mutmut_8` | `validate_path_component(part, what="Table name component")` → `validate_path_component(part, what=None)` | `what` only words a `ValidationError` that `_table_parts` catches and drops; it returns `None` either way. |
| `lakana_core.grants.authorization.x__table_parts__mutmut_11` | `validate_path_component(part, what="Table name component")` → `validate_path_component(part, what="XXTable name componentXX")` | `what` only words a `ValidationError` that `_table_parts` catches and drops; it returns `None` either way. |
| `lakana_core.grants.authorization.x__table_parts__mutmut_12` | `validate_path_component(part, what="Table name component")` → `validate_path_component(part, what="table name component")` | `what` only words a `ValidationError` that `_table_parts` catches and drops; it returns `None` either way. |
| `lakana_core.grants.authorization.x__table_parts__mutmut_13` | `validate_path_component(part, what="Table name component")` → `validate_path_component(part, what="TABLE NAME COMPONENT")` | `what` only words a `ValidationError` that `_table_parts` catches and drops; it returns `None` either way. |
| `lakana_core.grants.authorization.xǁGrantAuthorizationǁ_ids__mutmut_6` | `table_id: uuid.UUID \| None = None` → `table_id: uuid.UUID \| None = ""` | Read only for an object that is not a table, where it is compared with the id of a grant's table, and neither `None` nor an empty string equals a UUID. |
| `lakana_core.policy.cast_types.x_arrow_type__mutmut_18` | `if stored.startswith(head) and stored.endswith(")"):` → `if stored.startswith(head) or stored.endswith(")"):` | The last check compares the whole text with the one spelling of that type, so a text without the start or the end is refused either way. |
| `lakana_core.policy.cast_types.x_arrow_type__mutmut_24` | `first, comma, second = stored[len(head) : -1].partition(", ")` → `first, comma, second = stored[len(head) : -1].rpartition(", ")` | They differ only with a second comma, and then one of the two parts is not a number either way. |
| `lakana_core.policy.columns.x_binding_for__mutmut_18` | `NestedField(description.field_ids[spec.name], spec.name, StringType(), required=False)` → `NestedField(description.field_ids[spec.name], spec.name, StringType(), )` | Only the id and the name of the field are read; whether it is required plays no part in the binding. |
| `lakana_core.policy.columns.x_binding_for__mutmut_19` | `NestedField(description.field_ids[spec.name], spec.name, StringType(), required=False)` → `NestedField(description.field_ids[spec.name], spec.name, StringType(), required=True)` | Only the id and the name of the field are read; whether it is required plays no part in the binding. |
| `lakana_core.policy.columns.x_read_column_names__mutmut_4` | `return [spec.name for spec in read_table_description(catalog, p, ref, policy=policy).columns]` → `return [spec.name for spec in read_table_description(catalog, p, ref, policy=None).columns]` | `policy` only words a refusal, and the one caller catches it and rewords its own. |
| `lakana_core.policy.columns.x_read_table_description__mutmut_4` | `return catalog.describe_table(p, ref, with_actions=False)` → `return catalog.describe_table(p, ref, with_actions=None)` | `None` is as false as `False`. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_5` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = None` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_6` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "row filter" if (kind == "filter") and False else "mask"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_7` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "row filter" if (kind == "filter") or True else "mask"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_8` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "XXrow filterXX" if kind == "filter" else "mask"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_9` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "ROW FILTER" if kind == "filter" else "mask"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_10` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "row filter" if kind != "filter" else "mask"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_11` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "row filter" if kind == "XXfilterXX" else "mask"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_12` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "row filter" if kind == "FILTER" else "mask"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_13` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "row filter" if kind == "filter" else "XXmaskXX"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_14` | `kind_policy = "row filter" if kind == "filter" else "mask"` → `kind_policy = "row filter" if kind == "filter" else "MASK"` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_27` | `names = read_column_names(catalog, p, ref, policy=kind_policy)` → `names = read_column_names(catalog, p, ref, policy=None)` | The text only words a refusal of `read_column_names`, which the `except` right after it drops. |
| `lakana_core.policy.columns.x_validate_for_table__mutmut_32` | `names = None` → `names = ""` | No names and an empty text both hold no column, so the refusal has the same words. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_19` | `or target.args.get("nested")` → `or target.args.get(None)` | A nested type is none of the date and timestamp types compared below, so the cast is refused all the same. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_20` | `or target.args.get("nested")` → `or target.args.get("XXnestedXX")` | A nested type is none of the date and timestamp types compared below, so the cast is refused all the same. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_21` | `or target.args.get("nested")` → `or target.args.get("NESTED")` | A nested type is none of the date and timestamp types compared below, so the cast is refused all the same. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_31` | `"for example DATE '2026-01-01'."` → `"XXfor example DATE '2026-01-01'.XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_32` | `"for example DATE '2026-01-01'."` → `"for example date '2026-01-01'."` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_33` | `"for example DATE '2026-01-01'."` → `"FOR EXAMPLE DATE '2026-01-01'."` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_42` | `"the seconds, for example TIMESTAMPTZ '2026-01-01 00:00:00+00:00': with its offset "` → `"XXthe seconds, for example TIMESTAMPTZ '2026-01-01 00:00:00+00:00': with its offset XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_44` | `"the seconds, for example TIMESTAMPTZ '2026-01-01 00:00:00+00:00': with its offset "` → `"THE SECONDS, FOR EXAMPLE TIMESTAMPTZ '2026-01-01 00:00:00+00:00': WITH ITS OFFSET "` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_45` | `"it is the same moment whatever the host's time zone."` → `"XXit is the same moment whatever the host's time zone.XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expressions.x__check_typed_literal__mutmut_46` | `"it is the same moment whatever the host's time zone."` → `"IT IS THE SAME MOMENT WHATEVER THE HOST'S TIME ZONE."` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expressions.x_columns_of__mutmut_8` | `parsed = sql_dialect.parse_one(sql_expr, dialect=dialect, into=exp.Condition)` → `parsed = sql_dialect.parse_one(sql_expr, into=exp.Condition)` | `duckdb` is the default of the parameter that is left out. |
| `lakana_core.policy.expressions.x_validate_restricted_expression__mutmut_14` | `parsed = sql_dialect.parse_one(sql_expr, dialect=dialect, into=exp.Condition)` → `parsed = sql_dialect.parse_one(sql_expr, into=exp.Condition)` | `duckdb` is the default of the parameter that is left out. |
| `lakana_core.policy.expressions.x_validate_restricted_expression__mutmut_19` | `sql_dialect.render(parsed, dialect)  # every read of the table writes it back` → `sql_dialect.render(parsed, )  # every read of the table writes it back` | `duckdb` is the default of the parameter that is left out. |
| `lakana_core.policy.expressions.x_validate_restricted_expression__mutmut_23` | `problem = syntax_problem(exc, sql_expr) if reader_error else None` → `problem = syntax_problem(exc, sql_expr) if (reader_error) or True else None` | `syntax_problem` gives `None` for an error that is not sqlglot's, which is the value of the other branch. |
| `lakana_core.policy.expressions.x_validate_restricted_expression__mutmut_32` | `reason = "it could not be read"` → `reason = "XXit could not be readXX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expressions.x_validate_restricted_expression__mutmut_71` | `return cast(exp.Expression, parsed)` → `return cast(None, parsed)` | `typing.cast` returns its second argument whatever the first one is. |
| `lakana_core.policy.expression_types.x__column_fits__mutmut_9` | `return (found.bits or 64) <= (target.bits or 64)` → `return (found.bits or 65) <= (target.bits or 64)` | The number is always set for this kind of type and never 0, so the default after `or` is not used. |
| `lakana_core.policy.expression_types.x__column_fits__mutmut_12` | `return (found.bits or 64) <= (target.bits or 64)` → `return (found.bits or 64) <= (target.bits or 65)` | The number is always set for this kind of type and never 0, so the default after `or` is not used. |
| `lakana_core.policy.expression_types.x__column_fits__mutmut_60` | `return _INT_DIGITS[found.bits or 64] <= before_target` → `return _INT_DIGITS[found.bits or 65] <= before_target` | The number is always set for this kind of type and never 0, so the default after `or` is not used. |
| `lakana_core.policy.expression_types.x__column_type__mutmut_79` | `first, second = params.rstrip(") ").split(",")` → `first, second = params.rstrip("XX) XX").split(",")` | The characters are only stripped from the end of the parameters, whose text is in lower case, so an `X` is never there. |
| `lakana_core.policy.expression_types.x__group__mutmut_2` | `return "number"` → `return "XXnumberXX"` | The name of the group is only compared with the names this function returns. |
| `lakana_core.policy.expression_types.x__group__mutmut_3` | `return "number"` → `return "NUMBER"` | The name of the group is only compared with the names this function returns. |
| `lakana_core.policy.expression_types.x__group__mutmut_5` | `return "temporal"` → `return "XXtemporalXX"` | The name of the group is only compared with the names this function returns. |
| `lakana_core.policy.expression_types.x__group__mutmut_6` | `return "temporal"` → `return "TEMPORAL"` | The name of the group is only compared with the names this function returns. |
| `lakana_core.policy.expression_types.x__rule_for__mutmut_12` | `bits = target.bits or 64` → `bits = target.bits or 65` | The number is always set for this kind of type and never 0, so the default after `or` is not used. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁcheck_comparison__mutmut_17` | `"comparing with NULL never matches a row (the result is always NULL). "` → `"XXcomparing with NULL never matches a row (the result is always NULL). XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁcheck_comparison__mutmut_20` | `` "`IS NULL` is not supported yet; compare the column with a value instead." `` → `` "XX`IS NULL` is not supported yet; compare the column with a value instead.XX" `` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁcheck_comparison__mutmut_21` | `` "`IS NULL` is not supported yet; compare the column with a value instead." `` → `` "`is null` is not supported yet; compare the column with a value instead." `` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁcheck_comparison__mutmut_22` | `` "`IS NULL` is not supported yet; compare the column with a value instead." `` → `` "`IS NULL` IS NOT SUPPORTED YET; COMPARE THE COLUMN WITH A VALUE INSTEAD." `` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁcheck_comparison__mutmut_41` | `self._refuse_timestamptz(left, left_type, right, right_type)` → `self._refuse_timestamptz(left, left_type, right, None)` | `_refuse_timestamptz` always refuses and does not read the type of the right side. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁcheck_mask__mutmut_12` | `"so the mask cannot be checked."` → `"XXso the mask cannot be checked.XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁcheck_mask__mutmut_13` | `"so the mask cannot be checked."` → `"SO THE MASK CANNOT BE CHECKED."` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_check_numbers__mutmut_38` | `"whole numbers, float or double with float or double, decimals of the same "` → `"XXwhole numbers, float or double with float or double, decimals of the same XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_check_numbers__mutmut_39` | `"whole numbers, float or double with float or double, decimals of the same "` → `"WHOLE NUMBERS, FLOAT OR DOUBLE WITH FLOAT OR DOUBLE, DECIMALS OF THE SAME "` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_check_numbers__mutmut_40` | `"precision and scale)."` → `"XXprecision and scale).XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_check_numbers__mutmut_41` | `"precision and scale)."` → `"PRECISION AND SCALE)."` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_column__mutmut_3` | `found = self._by_lower.get(node.name.lower(), [])` → `found = self._by_lower.get(node.name.lower(), None)` | `None` and an empty list are both false, and that is all that is asked before the refusal. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_column__mutmut_5` | `found = self._by_lower.get(node.name.lower(), [])` → `found = self._by_lower.get(node.name.lower(), )` | `None` and an empty list are both false, and that is all that is asked before the refusal. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_12` | `plain = node.name.replace(".", "", 1).isdecimal() and node.name.isascii()` → `plain = node.name.replace(".", "", ).isdecimal() and node.name.isascii()` | A number with two points is refused as unreadable before this line. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_15` | `plain = node.name.replace(".", "", 1).isdecimal() and node.name.isascii()` → `plain = node.name.replace(".", "", 2).isdecimal() and node.name.isascii()` | A number with two points is refused as unreadable before this line. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_19` | `return _Type("integer", "a number", kind="literal", value=value, plain=True)` → `return _Type("integer", "a number", kind=None, value=value, plain=True)` | The kind is only compared with those of columns (`int`, `decimal`, `float`, `double`, `ns`), and none of these values is one of them. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_24` | `return _Type("integer", "a number", kind="literal", value=value, plain=True)` → `return _Type("integer", "a number", value=value, plain=True)` | The kind is only compared with those of columns (`int`, `decimal`, `float`, `double`, `ns`), and none of these values is one of them. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_31` | `return _Type("integer", "a number", kind="literal", value=value, plain=True)` → `return _Type("integer", "a number", kind="XXliteralXX", value=value, plain=True)` | The kind is only compared with those of columns (`int`, `decimal`, `float`, `double`, `ns`), and none of these values is one of them. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_32` | `return _Type("integer", "a number", kind="literal", value=value, plain=True)` → `return _Type("integer", "a number", kind="LITERAL", value=value, plain=True)` | The kind is only compared with those of columns (`int`, `decimal`, `float`, `double`, `ns`), and none of these values is one of them. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_36` | `return _Type("fractional", "a decimal number", kind="literal", value=value, plain=plain)` → `return _Type("fractional", "a decimal number", kind=None, value=value, plain=plain)` | The kind is only compared with those of columns (`int`, `decimal`, `float`, `double`, `ns`), and none of these values is one of them. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_41` | `return _Type("fractional", "a decimal number", kind="literal", value=value, plain=plain)` → `return _Type("fractional", "a decimal number", value=value, plain=plain)` | The kind is only compared with those of columns (`int`, `decimal`, `float`, `double`, `ns`), and none of these values is one of them. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_48` | `return _Type("fractional", "a decimal number", kind="literal", value=value, plain=plain)` → `return _Type("fractional", "a decimal number", kind="XXliteralXX", value=value, plain=plain)` | The kind is only compared with those of columns (`int`, `decimal`, `float`, `double`, `ns`), and none of these values is one of them. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_49` | `return _Type("fractional", "a decimal number", kind="literal", value=value, plain=plain)` → `return _Type("fractional", "a decimal number", kind="LITERAL", value=value, plain=plain)` | The kind is only compared with those of columns (`int`, `decimal`, `float`, `double`, `ns`), and none of these values is one of them. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_literal_type__mutmut_26` | `return _Type("integer", "a number", kind="literal", value=value, plain=True)` → `return _Type("integer", "a number", kind="literal", value=value, )` | `True` is the default of the field. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_mismatch__mutmut_71` | `example = _EXAMPLE_VALUE.get(family, "a value of its own type")` → `example = _EXAMPLE_VALUE.get(family, None)` | Every type without an example of its own has returned before this line, so the default is not used. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_mismatch__mutmut_73` | `example = _EXAMPLE_VALUE.get(family, "a value of its own type")` → `example = _EXAMPLE_VALUE.get(family, )` | Every type without an example of its own has returned before this line, so the default is not used. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_mismatch__mutmut_74` | `example = _EXAMPLE_VALUE.get(family, "a value of its own type")` → `example = _EXAMPLE_VALUE.get(family, "XXa value of its own typeXX")` | Every type without an example of its own has returned before this line, so the default is not used. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁ_mismatch__mutmut_75` | `example = _EXAMPLE_VALUE.get(family, "a value of its own type")` → `example = _EXAMPLE_VALUE.get(family, "A VALUE OF ITS OWN TYPE")` | Every type without an example of its own has returned before this line, so the default is not used. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁrequire_known__mutmut_8` | `"cannot compare. Use only columns of a simple type (text, number, boolean, "` → `"cannot compare. use only columns of a simple type (text, number, boolean, "` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁrequire_known__mutmut_10` | `"date or timestamp). Unsigned integers and nested types are not supported yet. "` → `"XXdate or timestamp). Unsigned integers and nested types are not supported yet. XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁrequire_known__mutmut_13` | `"Filter on another column, "` → `"XXFilter on another column, XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁrequire_known__mutmut_14` | `"Filter on another column, "` → `"filter on another column, "` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁrequire_known__mutmut_15` | `"Filter on another column, "` → `"FILTER ON ANOTHER COLUMN, "` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁrequire_known__mutmut_16` | `"or on a table written by Lakana (an Iceberg table, for example one made with "` → `"XXor on a table written by Lakana (an Iceberg table, for example one made with XX"` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁrequire_known__mutmut_19` | `` "`lakana sql ... --into`)." `` → `` "XX`lakana sql ... --into`).XX" `` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.expression_types.xǁ_Checkerǁrequire_known__mutmut_20` | `` "`lakana sql ... --into`)." `` → `` "`LAKANA SQL ... --INTO`)." `` | Changes only letter case or adds marks in the wording of a refusal; what is refused or recorded is the same, and no test should hold the whole sentence fixed. |
| `lakana_core.policy.field_binding.x_rename_columns__mutmut_6` | `parsed = sql_dialect.parse_one(expression, dialect="duckdb", into=exp.Condition)` → `parsed = sql_dialect.parse_one(expression, into=exp.Condition)` | `duckdb` is the default of the parameter that is left out. |
| `lakana_core.policy.own.x_refuse_masking_a_read_column__mutmut_29` | `ref = PrincipalRef(id=maker.id, name=maker.name, type=maker.type)` → `ref = PrincipalRef(id=maker.id, name=None, type=maker.type)` | `any_names` reads only the id of the person. |
| `lakana_core.policy.own.x_refuse_masking_a_read_column__mutmut_30` | `ref = PrincipalRef(id=maker.id, name=maker.name, type=maker.type)` → `ref = PrincipalRef(id=maker.id, name=maker.name, type=None)` | `any_names` reads only the id of the person. |
| `lakana_core.policy.own.x_refuse_reading_masked_columns__mutmut_14` | `now = resolver.resolve(p, ref, table_id=table_id)` → `now = resolver.resolve(p, None, table_id=table_id)` | The reference is only used to find the table when no id is given, and the id is always given. |
| `lakana_core.policy.resolver.x__applies_to__mutmut_4` | `return or_(direct, model.group_id.in_(group_ids)) if group_ids else direct` → `return or_(direct, model.group_id.in_(group_ids)) if (group_ids) or True else direct` | `IN` with an empty list is false for every row, so nothing is added. |
| `lakana_core.policy.resolver.x__resolved_text__mutmut_32` | `resolved.names.get(column, column) if column is not None else None,` → `resolved.names.get(column, column) if (column is not None) or True else None,` | The names hold the mask's column unless it is gone, and then the caller does not read the name. |
| `lakana_core.policy.resolver.x__resolved_text__mutmut_34` | `resolved.names.get(column, column) if column is not None else None,` → `resolved.names.get(column, None) if column is not None else None,` | The names hold the mask's column unless it is gone, and then the caller does not read the name. |
| `lakana_core.policy.resolver.x__resolved_text__mutmut_35` | `resolved.names.get(column, column) if column is not None else None,` → `resolved.names.get(column) if column is not None else None,` | The names hold the mask's column unless it is gone, and then the caller does not read the name. |
| `lakana_core.policy.resolver.x__resolved_text__mutmut_36` | `resolved.names.get(column, column) if column is not None else None,` → `resolved.names.get(column, ) if column is not None else None,` | The names hold the mask's column unless it is gone, and then the caller does not read the name. |
| `lakana_core.policy.resolver.x__substitute_context_functions__mutmut_8` | `parsed = sql_dialect.parse_one(expression, dialect=dialect, into=exp.Condition)` → `parsed = sql_dialect.parse_one(expression, into=exp.Condition)` | `duckdb` is the default of the parameter that is left out. |
| `lakana_core.policy.resolver.x__substitute_context_functions__mutmut_38` | `return sql_dialect.render(parsed, dialect)` → `return sql_dialect.render(parsed, )` | `duckdb` is the default of the parameter that is left out. |
| `lakana_core.policy.resolver.xǁPolicyResolverǁany_applies__mutmut_8` | `query = select(model.id).where(` → `query = select(None).where(` | Only whether a row comes back is asked, not what is in it nor how many there are. |
| `lakana_core.policy.resolver.xǁPolicyResolverǁany_applies__mutmut_31` | `if self._session.execute(query.limit(1)).first() is not None:` → `if self._session.execute(query.limit(None)).first() is not None:` | Only whether a row comes back is asked, not what is in it nor how many there are. |
| `lakana_core.policy.resolver.xǁPolicyResolverǁany_applies__mutmut_32` | `if self._session.execute(query.limit(1)).first() is not None:` → `if self._session.execute(query.limit(2)).first() is not None:` | Only whether a row comes back is asked, not what is in it nor how many there are. |
| `lakana_core.policy.shown.x_shown_policies__mutmut_3` | `fields = None` → `fields = ""` | It stands only for a policy without a table, which is shown as written either way. |
| `lakana_core.policy.shown.xǁPolicyShowingǁlist_page__mutmut_94` | `descending=False,` → `descending=None,` | The direction comes from the request or from `_sorts`; this field is not read. |
| `lakana_core.policy.shown.xǁPolicyShowingǁlist_page__mutmut_108` | `descending=False,` → `descending=True,` | The direction comes from the request or from `_sorts`; this field is not read. |
| `lakana_core.policy.table_lock.x_lock_policy_tables__mutmut_14` | `select(Environment.id)` → `select(None)` | The rows are locked by the statement; what it selects from them is not read. |
