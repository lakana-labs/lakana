"""Tests for `lakana grant|row-filter|column-mask|secret|audit *`."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import FakeApi, invoke, make_state

_GRANT = {
    "id": "g1",
    "principal_id": "p1",
    "group_id": None,
    "role": "ANALYST",
    "action": None,
    "kind": "ENVIRONMENT",
    "environment": "dev",
    "namespace": None,
    "table": None,
    "granted_by": "a1",
    "granted_at": "2026-01-01T00:00:00+00:00",
}


def test_grant_create_upper_cases_and_forwards_the_securable(tmp_path: Path) -> None:
    """Roles and kinds are case-insensitive on the command line."""
    api = FakeApi()
    api.on("POST", "/api/v1/grants", status=201, json=_GRANT)

    result = invoke(
        make_state(tmp_path, api),
        "grant",
        "create",
        "--principal",
        "bob",
        "--role",
        "analyst",
        "--kind",
        "environment",
        "--env",
        "dev",
    )

    assert result.exit_code == 0, result.stderr
    body = json.loads(api.requests[0].content)
    assert (body["principal"], body["role"], body["kind"], body["environment"]) == (
        "bob",
        "ANALYST",
        "ENVIRONMENT",
        "dev",
    )


def test_grant_create_needs_exactly_one_subject_and_one_privilege(tmp_path: Path) -> None:
    """Both or neither of --principal/--group (or --role/--action) is a usage error."""
    state = make_state(tmp_path, FakeApi())

    assert (
        invoke(state, "grant", "create", "--role", "ANALYST", "--kind", "INSTANCE").exit_code == 2
    )
    assert (
        invoke(
            state,
            "grant",
            "create",
            "--principal",
            "a",
            "--group",
            "g",
            "--role",
            "ANALYST",
            "--kind",
            "INSTANCE",
        ).exit_code
        == 2
    )
    assert invoke(state, "grant", "create", "--principal", "a", "--kind", "INSTANCE").exit_code == 2


def test_grant_list_and_revoke(tmp_path: Path) -> None:
    """Filters are forwarded; revoke asks first."""
    api = FakeApi()
    api.on("GET", "/api/v1/grants", json={"items": [_GRANT], "next_cursor": None})
    api.on("DELETE", "/api/v1/grants/g1", status=204)

    listed = invoke(make_state(tmp_path, api), "grant", "list", "--principal", "bob")

    assert "g1" in listed.stdout
    assert api.requests[0].url.params["principal_name"] == "bob"
    assert invoke(make_state(tmp_path, api), "grant", "revoke", "g1").exit_code == 2
    assert invoke(make_state(tmp_path, api), "grant", "revoke", "g1", "--yes").exit_code == 0


def test_grant_list_shows_the_note_only_when_a_grant_has_one(tmp_path: Path) -> None:
    """A `note` column appears with a note; an older server's answer has none."""
    note = "no effect: MANAGE_GRANT needs the ADMIN role"
    stale = {**_GRANT, "id": "g2", "role": None, "action": "MANAGE_GRANT", "note": note}
    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/grants",
        json={"items": [{**_GRANT, "note": None}, stale], "next_cursor": None},
    )
    shown = invoke(make_state(tmp_path, api), "grant", "list").stdout
    assert "note" in shown and "no effect" in shown and "MANAGE_GRANT" in shown

    api = FakeApi()
    api.on("GET", "/api/v1/grants", json={"items": [{**_GRANT, "note": None}], "next_cursor": None})
    assert "note" not in invoke(make_state(tmp_path, api), "grant", "list").stdout

    api = FakeApi()
    api.on("GET", "/api/v1/grants", json={"items": [_GRANT], "next_cursor": None})
    older = invoke(make_state(tmp_path, api), "grant", "list")
    assert older.exit_code == 0 and "note" not in older.stdout

    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/grants",
        json={"items": [{**_GRANT, "note": None}, stale], "next_cursor": None},
    )
    rows = json.loads(invoke(make_state(tmp_path, api), "--output", "json", "grant", "list").stdout)
    assert [row["note"] for row in rows["items"]] == [None, note]


def test_row_filter_create_splits_the_table_name(tmp_path: Path) -> None:
    """`bronze.eu.sales` → namespace `bronze.eu`, table `sales`; env from the profile or flag."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/row-filters",
        status=201,
        json={
            "id": "r1",
            "principal_id": "p1",
            "group_id": None,
            "environment": "dev",
            "namespace": "bronze.eu",
            "table": "sales",
            "expression": "id > 1",
            "created_by": "a1",
            "created_at": "2026-01-01T00:00:00+00:00",
        },
    )

    result = invoke(
        make_state(tmp_path, api),
        "row-filter",
        "create",
        "bronze.eu.sales",
        "--principal",
        "bob",
        "--expression",
        "id > 1",
        "--env",
        "dev",
    )

    assert result.exit_code == 0, result.stderr
    body = json.loads(api.requests[0].content)
    assert (body["namespace"], body["table"], body["expression"]) == (
        "bronze.eu",
        "sales",
        "id > 1",
    )


def test_row_filter_list_and_revoke(tmp_path: Path) -> None:
    """Filters are forwarded to the list route; revoke asks first."""
    row_filter = {
        "id": "r1",
        "principal_id": "p1",
        "group_id": None,
        "environment": "dev",
        "namespace": "bronze",
        "table": "sales",
        "expression": "id > 1",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    api = FakeApi()
    api.on("GET", "/api/v1/row-filters", json={"items": [row_filter], "next_cursor": None})
    api.on("DELETE", "/api/v1/row-filters/r1", status=204)

    listed = invoke(
        make_state(tmp_path, api), "row-filter", "list", "--principal", "bob", "--env", "dev"
    )

    assert "r1" in listed.stdout
    assert api.requests[0].url.params["principal_name"] == "bob"
    assert invoke(make_state(tmp_path, api), "row-filter", "revoke", "r1").exit_code == 2
    assert invoke(make_state(tmp_path, api), "row-filter", "revoke", "r1", "--yes").exit_code == 0


def test_column_mask_create_and_revoke(tmp_path: Path) -> None:
    """A mask names the table and column; revoke asks first."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/column-masks",
        status=201,
        json={
            "id": "m1",
            "principal_id": None,
            "group_id": "g1",
            "environment": "dev",
            "namespace": "bronze",
            "table": "sales",
            "column": "region",
            "expression": "'X'",
            "created_by": "a1",
            "created_at": "2026-01-01T00:00:00+00:00",
        },
    )
    api.on("DELETE", "/api/v1/column-masks/m1", status=204)

    created = invoke(
        make_state(tmp_path, api),
        "column-mask",
        "create",
        "bronze.sales",
        "region",
        "--group",
        "eng",
        "--expression",
        "'X'",
        "--env",
        "dev",
    )

    assert created.exit_code == 0, created.stderr
    assert json.loads(api.requests[0].content)["column"] == "region"
    assert invoke(make_state(tmp_path, api), "column-mask", "revoke", "m1", "--yes").exit_code == 0


def test_policy_lists_show_whether_each_policy_is_bound(tmp_path: Path) -> None:
    """Both listings have a `bound` column of yes/no; JSON has the boolean."""
    row = {
        "principal_id": "p1",
        "group_id": None,
        "environment": "dev",
        "namespace": "bronze",
        "table": "sales",
        "expression": "id > 1",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/row-filters",
        json={"items": [{**row, "id": "r1", "bound": True}], "next_cursor": None},
    )
    api.on(
        "GET",
        "/api/v1/column-masks",
        json={"items": [{**row, "id": "m1", "column": "c", "bound": False}], "next_cursor": None},
    )

    filters = invoke(make_state(tmp_path, api), "row-filter", "list")
    masks = invoke(make_state(tmp_path, api), "column-mask", "list")
    as_json = invoke(make_state(tmp_path, api), "--output", "json", "row-filter", "list")

    assert "bound" in filters.stdout
    assert "yes" in next(line for line in filters.stdout.splitlines() if "r1" in line).split()
    assert "no" in next(line for line in masks.stdout.splitlines() if "m1" in line).split()
    assert '"bound": true' in as_json.stdout


def test_policy_lists_name_the_subject_from_the_answer(tmp_path: Path) -> None:
    """`subject` reads the answer's names, keeping the user/service words, in one request."""
    row = {
        "group_id": None,
        "environment": "dev",
        "namespace": "bronze",
        "table": "sales",
        "expression": "id > 1",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "bound": True,
    }
    bot = {"id": "p2", "name": "ci-bot", "principal_type": "SERVICE_ACCOUNT"}
    api = FakeApi()
    api.on(
        "GET",
        "/api/v1/row-filters",
        json={
            "items": [
                {**row, "id": "r1", "principal_id": "p2", "principal": bot, "group": None},
                {**row, "id": "r2", "principal_id": None, "group_id": "g7", "group": "analysts"},
            ],
            "next_cursor": None,
        },
    )
    api.on(
        "GET",
        "/api/v1/column-masks",
        json={
            "items": [
                {
                    **row,
                    "id": "m1",
                    "column": "c",
                    "principal_id": "p1",
                    "principal": {"id": "p1", "name": "kim.schulz", "principal_type": "USER"},
                }
            ],
            "next_cursor": None,
        },
    )

    filters = invoke(make_state(tmp_path, api), "row-filter", "list")
    masks = invoke(make_state(tmp_path, api), "column-mask", "list")

    assert "service ci-bot" in filters.stdout
    assert "group analysts" in filters.stdout
    assert "user kim.schulz" in masks.stdout
    assert "principal p1" not in masks.stdout and "group g7" not in filters.stdout
    assert len(api.requests) == 2


@pytest.mark.parametrize(
    ("command", "path"),
    [("row-filter", "/api/v1/row-filters"), ("column-mask", "/api/v1/column-masks")],
)
def test_a_policy_list_without_a_flag_lists_every_page(
    tmp_path: Path, command: str, path: str
) -> None:
    """No flag lists every policy, page after page; `--env` alone sends only the environment."""
    row = {
        "principal_id": None,
        "group_id": "g1",
        "environment": "dev",
        "namespace": "bronze",
        "table": "sales",
        "column": "region",
        "expression": "'X'",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
    }

    def respond(request: httpx.Request) -> httpx.Response:
        if "cursor" in request.url.params:
            return httpx.Response(
                200, json={"items": [{**row, "id": "second-page"}], "next_cursor": None}
            )
        return httpx.Response(
            200, json={"items": [{**row, "id": "first-page"}], "next_cursor": "c2"}
        )

    api = FakeApi()
    api.routes["GET", path] = respond

    listed = invoke(make_state(tmp_path, api), command, "list")
    by_env = invoke(make_state(tmp_path, api), command, "list", "--env", "dev")

    assert listed.exit_code == 0, listed.stdout
    assert "first-page" in listed.stdout and "second-page" in listed.stdout
    assert dict(api.requests[0].url.params) == {"limit": "100"}
    assert dict(api.requests[2].url.params) == {"environment": "dev", "limit": "100"}
    assert by_env.exit_code == 0


def test_column_mask_list(tmp_path: Path) -> None:
    """Filters are forwarded to the list route."""
    mask = {
        "id": "m1",
        "principal_id": None,
        "group_id": "g1",
        "environment": "dev",
        "namespace": "bronze",
        "table": "sales",
        "column": "region",
        "expression": "'X'",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
    }
    api = FakeApi()
    api.on("GET", "/api/v1/column-masks", json={"items": [mask], "next_cursor": None})

    listed = invoke(
        make_state(tmp_path, api), "column-mask", "list", "--group", "eng", "--env", "dev"
    )

    assert "m1" in listed.stdout
    assert api.requests[0].url.params["group_name"] == "eng"


def test_secret_create_from_stdin_never_echoes_values(tmp_path: Path) -> None:
    """`--values-stdin` takes a JSON object; the values never appear in output."""
    api = FakeApi()
    api.on(
        "POST",
        "/api/v1/environments/dev/secrets",
        status=201,
        json={
            "id": "s1",
            "name": "s3",
            "environment": "dev",
            "created_by": "a1",
            "created_at": "2026-01-01T00:00:00+00:00",
            "format_version": 1,
            "key_id": "env",
        },
    )

    result = invoke(
        make_state(tmp_path, api),
        "secret",
        "create",
        "s3",
        "--env",
        "dev",
        "--values-stdin",
        input='{"access_key_id": "AKIAHIDDEN"}',
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(api.requests[0].content)["values"] == {"access_key_id": "AKIAHIDDEN"}
    assert "AKIAHIDDEN" not in result.stdout + result.stderr


def test_secret_values_input_is_validated(tmp_path: Path) -> None:
    """Neither or both inputs is a usage error (2); input that is not an object of text is 8."""
    state = make_state(tmp_path, FakeApi())

    assert invoke(state, "secret", "create", "s3", "--env", "dev").exit_code == 2
    assert (
        invoke(
            state,
            "secret",
            "create",
            "s3",
            "--env",
            "dev",
            "--value",
            "a=b",
            "--values-stdin",
            input="{}",
        ).exit_code
        == 2
    )
    assert (
        invoke(
            state, "secret", "create", "s3", "--env", "dev", "--values-stdin", input="not json"
        ).exit_code
        == 8
    )
    assert (
        invoke(
            state, "secret", "create", "s3", "--env", "dev", "--values-stdin", input="[1]"
        ).exit_code
        == 8
    )
    assert (
        invoke(
            state, "secret", "create", "s3", "--env", "dev", "--values-stdin", input='{"a": 1}'
        ).exit_code
        == 8
    )


def test_secret_create_with_a_malformed_value_never_echoes_it(tmp_path: Path) -> None:
    """A forgotten `=` (or an empty key) in `--value` never reaches stdout or stderr."""
    state = make_state(tmp_path, FakeApi())

    for value in ("AKIAHIDDEN", "=AKIAHIDDEN"):
        result = invoke(state, "secret", "create", "s3", "--env", "dev", "--value", value)
        assert result.exit_code == 2
        assert "AKIAHIDDEN" not in result.stdout + result.stderr


def test_secret_rotate_with_a_malformed_value_never_echoes_it(tmp_path: Path) -> None:
    """The same protection applies to `secret rotate`."""
    state = make_state(tmp_path, FakeApi())

    result = invoke(state, "secret", "rotate", "s3", "--env", "dev", "--value", "AKIAHIDDEN")

    assert result.exit_code == 2
    assert "AKIAHIDDEN" not in result.stdout + result.stderr


def test_secret_list_rotate_and_revoke(tmp_path: Path) -> None:
    """Rotate accepts `--value`; revoke asks first."""
    secret = {
        "id": "s1",
        "name": "s3",
        "environment": "dev",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "format_version": 1,
        "key_id": "env",
    }
    api = FakeApi()
    api.on("GET", "/api/v1/environments/dev/secrets", json={"items": [secret], "next_cursor": None})
    api.on("PATCH", "/api/v1/environments/dev/secrets/s3", json=secret)
    api.on("DELETE", "/api/v1/environments/dev/secrets/s3", status=204)

    listing = invoke(make_state(tmp_path, api), "secret", "list", "--env", "dev").stdout
    assert "s3" in listing
    assert "format_version" in listing
    assert (
        invoke(
            make_state(tmp_path, api), "secret", "rotate", "s3", "--env", "dev", "--value", "k=v"
        ).exit_code
        == 0
    )
    assert (
        invoke(
            make_state(tmp_path, api), "secret", "revoke", "s3", "--env", "dev", "--yes"
        ).exit_code
        == 0
    )


def test_audit_list_one_page_and_all_pages(tmp_path: Path) -> None:
    """Without `--all` JSON is the page; with `--all` it is one page of everything."""
    event = {
        "id": "e1",
        "occurred_at": "2026-01-01T00:00:00+00:00",
        "principal_id": "p1",
        "event_type": "GRANT_CREATED",
        "securable_kind": None,
        "securable_environment": None,
        "securable_namespace": None,
        "securable_table": None,
        "detail": {},
    }
    pages = {
        None: {"items": [event], "next_cursor": "c1"},
        "c1": {"items": [{**event, "id": "e2"}], "next_cursor": None},
    }
    api = FakeApi()
    api.routes["GET", "/api/v1/audit-events"] = lambda request: httpx.Response(
        200, json=pages[request.url.params.get("cursor")]
    )

    one = invoke(make_state(tmp_path, api), "--output", "json", "audit", "list", "--limit", "1")
    everything = invoke(
        make_state(tmp_path, api), "--output", "json", "audit", "list", "--limit", "1", "--all"
    )

    assert json.loads(one.stdout)["next_cursor"] == "c1"
    whole = json.loads(everything.stdout)
    assert ([e["id"] for e in whole["items"]], whole["next_cursor"]) == (["e1", "e2"], None)


def test_audit_list_shows_a_cursor_hint_in_table_mode(tmp_path: Path) -> None:
    """A further page in table mode prints a `--cursor` hint after the table."""
    event = {
        "id": "e1",
        "occurred_at": "2026-01-01T00:00:00+00:00",
        "principal_id": "p1",
        "event_type": "GRANT_CREATED",
        "securable_kind": None,
        "securable_environment": None,
        "securable_namespace": None,
        "securable_table": None,
        "detail": {},
    }
    api = FakeApi()
    api.on("GET", "/api/v1/audit-events", json={"items": [event], "next_cursor": "c1"})

    result = invoke(make_state(tmp_path, api), "audit", "list")

    assert result.exit_code == 0, result.stderr
    assert "More: --cursor c1" in result.stdout


def test_audit_list_table_shows_the_raw_type_of_an_unknown_event(tmp_path: Path) -> None:
    """An event of a type this release does not know shows `UNKNOWN (<raw>)` in the table."""
    base = {
        "occurred_at": "2026-01-01T00:00:00+00:00",
        "principal_id": "p1",
        "securable_kind": None,
        "securable_environment": None,
        "securable_namespace": None,
        "securable_table": None,
        "detail": {},
    }
    events = [
        {**base, "id": "e1", "event_type": "UNKNOWN", "event_type_raw": "FUTURE_THING"},
        {**base, "id": "e2", "event_type": "GRANT_CREATED", "event_type_raw": "GRANT_CREATED"},
    ]
    api = FakeApi()
    api.on("GET", "/api/v1/audit-events", json={"items": events, "next_cursor": None})

    result = invoke(make_state(tmp_path, api), "audit", "list")

    assert result.exit_code == 0, result.stderr
    assert "UNKNOWN (FUTURE_THING)" in result.stdout
    assert "GRANT_CREATED (" not in result.stdout


def test_audit_list_treats_a_naive_since_as_utc(tmp_path: Path) -> None:
    """`--since 2026-01-01T00:00:00` is sent with an explicit UTC offset."""
    api = FakeApi()
    api.on("GET", "/api/v1/audit-events", json={"items": [], "next_cursor": None})

    result = invoke(make_state(tmp_path, api), "audit", "list", "--since", "2026-01-01T00:00:00")

    assert result.exit_code == 0, result.stderr
    assert api.requests[0].url.params["since"] == "2026-01-01T00:00:00+00:00"


def test_audit_list_keeps_an_explicit_offset_on_since(tmp_path: Path) -> None:
    """`--since` with its own UTC offset is sent unchanged."""
    api = FakeApi()
    api.on("GET", "/api/v1/audit-events", json={"items": [], "next_cursor": None})

    result = invoke(
        make_state(tmp_path, api), "audit", "list", "--since", "2026-01-01T00:00:00+05:00"
    )

    assert result.exit_code == 0, result.stderr
    assert api.requests[0].url.params["since"] == "2026-01-01T00:00:00+05:00"


def test_audit_list_rejects_a_bad_timestamp_and_cursor_with_all(tmp_path: Path) -> None:
    """An unparsable `--since`, or `--cursor` with `--all`, is a usage error."""
    state = make_state(tmp_path, FakeApi())

    assert invoke(state, "audit", "list", "--since", "yesterday").exit_code == 2
    assert invoke(state, "audit", "list", "--all", "--cursor", "c1").exit_code == 2


def test_secret_list_shows_when_a_secret_was_rotated(tmp_path: Path) -> None:
    """`lakana secret list` has a `rotated_at` column."""
    secret = {
        "id": "s1",
        "name": "pypi",
        "environment": "dev",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "rotated_at": "2026-02-01T00:00:00+00:00",
    }
    api = FakeApi()
    api.on("GET", "/api/v1/environments/dev/secrets", json={"items": [secret], "next_cursor": None})

    listing = invoke(
        make_state(tmp_path, api), "--output", "json", "secret", "list", "--env", "dev"
    )

    assert listing.exit_code == 0, listing.stderr
    assert json.loads(listing.stdout)["items"][0]["rotated_at"] == "2026-02-01T00:00:00+00:00"


def test_secret_bind_sends_exactly_one_use(tmp_path: Path) -> None:
    """`lakana secret bind` takes exactly one of the four use options."""
    secret = {
        "id": "s1",
        "name": "pypi",
        "environment": "dev",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "format_version": 2,
        "key_id": "env",
        "use": "package_index",
        "use_target": "corp",
        "use_target_url": "https://corp.example.org/simple",
    }
    api = FakeApi()
    api.on("PUT", "/api/v1/environments/dev/secrets/pypi/use", json=secret)
    api.on("GET", "/api/v1/environments/dev/secrets", json={"items": [secret], "next_cursor": None})

    result = invoke(
        make_state(tmp_path, api), "secret", "bind", "pypi", "--env", "dev", "--index", "corp"
    )

    assert result.exit_code == 0, result.stderr
    assert (
        "Bound secret pypi in dev to package index corp (https://corp.example.org/simple)"
        in result.stdout
    )
    (sent,) = [r for r in api.requests if r.method == "PUT"]
    assert json.loads(sent.content) == {"kind": "package_index", "target": "corp"}
    listing = invoke(make_state(tmp_path, api), "secret", "list", "--env", "dev")
    assert "package_index" in listing.stdout
    assert "corp" in listing.stdout
    both = invoke(
        make_state(tmp_path, api),
        "secret",
        "bind",
        "pypi",
        "--env",
        "dev",
        "--index",
        "corp",
        "--own-env",
    )
    assert both.exit_code == 2
    assert "Pass only one of --index, --repo, --connection or --own-env" in both.output
    neither = invoke(make_state(tmp_path, api), "secret", "bind", "pypi", "--env", "dev")
    assert neither.exit_code == 2
    assert "Pass exactly one of --index, --repo, --connection or --own-env" in neither.output


def test_secret_create_with_a_use_sends_it(tmp_path: Path) -> None:
    """`--index`, `--repo` and `--own-env` put the use into the create request."""
    secret = {
        "id": "s1",
        "name": "pypi",
        "environment": "dev",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "format_version": 2,
        "key_id": "env",
        "use": "package_index",
        "use_target": "corp",
        "use_target_url": "https://corp.example.org/simple",
    }
    api = FakeApi()
    api.on("POST", "/api/v1/environments/dev/secrets", status=201, json=secret)

    result = invoke(
        make_state(tmp_path, api),
        "secret",
        "create",
        "pypi",
        "--env",
        "dev",
        "--value",
        "password=pw",
        "--index",
        "corp",
    )

    assert result.exit_code == 0, result.stderr
    assert (
        "Created secret pypi in dev, bound to package index corp "
        "(https://corp.example.org/simple)" in result.stdout
    )
    assert json.loads(api.requests[-1].content)["use"] == {
        "kind": "package_index",
        "target": "corp",
    }
    own = invoke(
        make_state(tmp_path, api),
        "secret",
        "create",
        "pypi",
        "--env",
        "dev",
        "--value",
        "password=pw",
        "--own-env",
    )
    assert own.exit_code == 0, own.stderr
    assert json.loads(api.requests[-1].content)["use"] == {"kind": "environment", "target": None}
    plain = invoke(
        make_state(tmp_path, api),
        "secret",
        "create",
        "pypi",
        "--env",
        "dev",
        "--value",
        "password=pw",
    )
    assert "use" not in json.loads(api.requests[-1].content)
    assert plain.exit_code == 0, plain.stderr


def test_secret_create_refuses_two_uses(tmp_path: Path) -> None:
    """At most one use option is accepted, and nothing is sent."""
    api = FakeApi()
    result = invoke(
        make_state(tmp_path, api),
        "secret",
        "create",
        "pypi",
        "--env",
        "dev",
        "--value",
        "password=pw",
        "--index",
        "corp",
        "--repo",
        "repo",
    )

    assert result.exit_code == 2
    assert "Pass only one of --index, --repo, --connection or --own-env" in result.output
    assert api.requests == []


def test_secret_bind_prints_a_long_url_whole(tmp_path: Path) -> None:
    """The URL a secret goes to is never cut, however long."""
    url = "https://corp.example.org/" + "a" * 300 + "/simple"
    secret = {
        "id": "s1",
        "name": "pypi",
        "environment": "dev",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "format_version": 2,
        "key_id": "env",
        "use": "package_index",
        "use_target": "corp",
        "use_target_url": url,
    }
    api = FakeApi()
    api.on("PUT", "/api/v1/environments/dev/secrets/pypi/use", json=secret)

    result = invoke(
        make_state(tmp_path, api), "secret", "bind", "pypi", "--env", "dev", "--index", "corp"
    )

    assert result.exit_code == 0, result.stderr
    assert url in result.stdout


def test_secret_bind_to_a_connection(tmp_path: Path) -> None:
    """`--connection CONN` sends the use `connection` and says what the secret now serves."""
    secret = {
        "id": "s1",
        "name": "crm-db-connection",
        "environment": "prod",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "format_version": 2,
        "key_id": "env",
        "use": "connection",
        "use_target": "crm-db",
        "use_target_url": "db.example.com:5432",
    }
    api = FakeApi()
    api.on("PUT", "/api/v1/environments/prod/secrets/crm-db-connection/use", json=secret)

    result = invoke(
        make_state(tmp_path, api),
        "secret",
        "bind",
        "crm-db-connection",
        "--env",
        "prod",
        "--connection",
        "crm-db",
    )

    assert result.exit_code == 0, result.output
    (sent,) = [r for r in api.requests if r.method == "PUT"]
    assert json.loads(sent.content) == {"kind": "connection", "target": "crm-db"}
    assert (
        "Bound secret crm-db-connection in prod to connection crm-db (db.example.com:5432); "
        "it is now the secret the connection uses" in result.stdout
    )
    both = invoke(
        make_state(tmp_path, api),
        "secret",
        "bind",
        "x",
        "--env",
        "prod",
        "--connection",
        "crm-db",
        "--index",
        "corp",
    )
    assert both.exit_code == 2
    assert "Pass only one of --index, --repo, --connection or --own-env" in both.output


def test_audit_list_by_kind(tmp_path: Path) -> None:
    """`--kind` sends the kind as given, also one this release does not list (#964)."""
    api = FakeApi()
    api.on("GET", "/api/v1/audit-events", json={"items": [], "next_cursor": None})

    result = invoke(make_state(tmp_path, api), "audit", "list", "--kind", "connection")
    everything = invoke(make_state(tmp_path, api), "audit", "list", "--kind", "connection", "--all")
    other = invoke(make_state(tmp_path, api), "audit", "list", "--kind", "secret")

    assert result.exit_code == 0, result.output
    assert everything.exit_code == 0, everything.output
    assert other.exit_code == 0, other.output
    assert [r.url.params.get("kind") for r in api.requests] == [
        "connection",
        "connection",
        "secret",
    ]


def test_secret_create_bound_to_a_connection(tmp_path: Path) -> None:
    """`secret create --connection CONN` creates the secret bound to that connection."""
    secret = {
        "id": "s1",
        "name": "crm-pw",
        "environment": "prod",
        "created_by": "a1",
        "created_at": "2026-01-01T00:00:00+00:00",
        "format_version": 2,
        "key_id": "env",
        "use": "connection",
        "use_target": "crm-db",
        "use_target_url": "db.example.com:5432",
    }
    api = FakeApi()
    api.on("POST", "/api/v1/environments/prod/secrets", status=201, json=secret)

    result = invoke(
        make_state(tmp_path, api),
        "secret",
        "create",
        "crm-pw",
        "--env",
        "prod",
        "--value",
        "password=pw",
        "--connection",
        "crm-db",
    )

    assert result.exit_code == 0, result.output
    assert json.loads(api.requests[-1].content)["use"] == {"kind": "connection", "target": "crm-db"}
    assert (
        "Created secret crm-pw in prod, bound to connection crm-db (db.example.com:5432)"
        in result.stdout
    )
