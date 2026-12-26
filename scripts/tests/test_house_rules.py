"""Tests for `scripts/house_rules.py`: every public surface follows the house rules."""

import json
import re
from pathlib import Path

import pytest

from scripts.house_rules import (
    DOMAIN_VERBS,
    NAMED_VIEWS,
    NOT_LISTS,
    RULES,
    SDK_ROUTES,
    Violation,
    cli_violations,
    main,
    rest_violations,
    sdk_violations,
    violations_in,
)

ROOT = Path(__file__).resolve().parents[2]

_PAGE_LIMIT = {
    "name": "limit",
    "in": "query",
    "schema": {"type": "integer", "default": 100, "minimum": 1, "maximum": 1000},
}
_CURSOR = {"name": "cursor", "in": "query", "schema": {"type": "string"}}


def _api(paths: dict, schemas: dict | None = None) -> dict:
    """Build an OpenAPI document.

    Parameters
    ----------
    paths
        Its paths.
    schemas
        Its component schemas.

    Returns
    -------
    dict
        The document.
    """
    return {"openapi": "3.1.0", "paths": paths, "components": {"schemas": schemas or {}}}


def _get(schema: dict, parameters: list | None = None, status: str = "200") -> dict:
    """Build an operation that answers `schema`.

    Parameters
    ----------
    schema
        The JSON schema of its answer.
    parameters
        Its parameters.
    status
        Its success status.

    Returns
    -------
    dict
        The operation.
    """
    return {
        "parameters": parameters or [],
        "responses": {status: {"content": {"application/json": {"schema": schema}}}},
    }


_PAGE = {
    "type": "object",
    "properties": {"items": {"type": "array"}, "next_cursor": {"type": ["string", "null"]}},
}


def _rest(paths: dict, schemas: dict | None = None) -> set[Violation]:
    """Find the REST violations of a document.

    Parameters
    ----------
    paths
        Its paths.
    schemas
        Its component schemas.

    Returns
    -------
    set[Violation]
        The violations.
    """
    return set(rest_violations(_api(paths, schemas)))


def test_a_list_that_follows_the_rules_passes() -> None:
    """A page object with a capped `limit` and a `cursor` is the rule."""
    assert _rest({"/api/v1/things": {"get": _get(_PAGE, [_PAGE_LIMIT, _CURSOR])}}) == set()


def test_a_new_bare_array_list_fails() -> None:
    """A list that answers a bare array breaks the list shape."""
    found = _rest({"/api/v1/things": {"get": _get({"type": "array"}, [_PAGE_LIMIT, _CURSOR])}})
    assert found == {Violation("rest-list-shape", "GET /api/v1/things")}


def test_a_page_without_a_next_cursor_fails() -> None:
    """A page object names its next cursor."""
    page = {"type": "object", "properties": {"items": {"type": "array"}}}
    found = _rest({"/api/v1/things": {"get": _get(page, [_PAGE_LIMIT, _CURSOR])}})
    assert found == {Violation("rest-list-shape", "GET /api/v1/things")}


def test_a_list_without_a_cursor_or_a_limit_fails() -> None:
    """A list takes `cursor` and `limit`."""
    found = _rest({"/api/v1/things": {"get": _get(_PAGE)}})
    assert found == {
        Violation("rest-list-cursor", "GET /api/v1/things"),
        Violation("rest-list-limit", "GET /api/v1/things"),
    }


def test_a_list_limit_with_another_default_or_cap_fails() -> None:
    """A list's `limit` defaults to 100 and is capped at 1,000."""
    limit = {"name": "limit", "in": "query", "schema": {"default": 50, "maximum": 200}}
    found = _rest({"/api/v1/things": {"get": _get(_PAGE, [limit, _CURSOR])}})
    assert found == {
        Violation("rest-list-limit", "GET /api/v1/things"),
        Violation("rest-limit-maximum", "GET /api/v1/things"),
    }


def test_a_limit_whose_keywords_sit_on_the_parameter_passes() -> None:
    """`default` and `maximum` may be written on the parameter instead of its schema."""
    limit = {"name": "limit", "in": "query", "default": 100, "maximum": 1000}
    assert _rest({"/api/v1/things": {"get": _get(_PAGE, [limit, _CURSOR])}}) == set()


def test_a_new_list_under_its_own_name_fails() -> None:
    """`{"things": [...]}` on `/things` is a list, whatever its key."""
    answer = {"type": "object", "properties": {"things": {"type": "array"}}}
    found = _rest({"/api/v1/things": {"get": _get(answer)}})
    assert found == {
        Violation("rest-list-shape", "GET /api/v1/things"),
        Violation("rest-list-cursor", "GET /api/v1/things"),
        Violation("rest-list-limit", "GET /api/v1/things"),
    }


def test_a_paged_answer_with_one_array_is_a_list() -> None:
    """One array and a sign of paging (`limit`, `cursor`, `next_cursor`, `has_more`) is a list."""
    answer = {
        "type": "object",
        "properties": {"results": {"type": "array"}, "has_more": {"type": "boolean"}},
    }
    found = _rest({"/api/v1/search": {"get": _get(answer)}})
    assert Violation("rest-list-shape", "GET /api/v1/search") in found


def test_an_object_with_an_array_property_is_not_a_list() -> None:
    """A table with its columns, or a status with its causes, is one object."""
    table = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "columns": {"type": "array"}},
    }
    status = {"type": "object", "properties": {"causes": {"type": "array"}}}
    found = _rest(
        {
            "/api/v1/tables/{name}": {"get": _get(table)},
            "/api/v1/status": {"get": _get(status)},
        }
    )
    assert found == set()


def test_only_the_named_routes_leave_the_list_rules_and_their_limit_keeps_a_maximum() -> None:
    """Each is excused by its own name, with a reason; a neighbour that answers the same is not."""
    walk = "/api/v1/environments/{env}/orphaned-locations"
    tests = "/api/v1/environments/{env}/connection-tests"
    capped = {"name": "limit", "in": "query", "schema": {"default": 200, "maximum": 200}}
    endless = {"name": "limit", "in": "query", "schema": {"default": 200}}
    array = {"type": "array"}
    assert _rest({walk: {"get": _get(array)}, tests: {"post": _get(_PAGE, [capped])}}) == set()
    assert _rest({tests: {"post": _get(_PAGE, [endless])}}) == {
        Violation("rest-limit-maximum", "POST /api/v1/environments/{}/connection-tests")
    }
    neighbour = _rest({"/api/v1/environments/{env}/orphans": {"get": _get(array)}})
    assert "rest-list-shape" in {v.rule for v in neighbour}
    assert all(reason for reason in NOT_LISTS.values())


def test_a_page_reached_through_a_reference_is_a_list() -> None:
    """The answer's schema is followed through ``$ref``."""
    found = _rest(
        {"/api/v1/things": {"get": _get({"$ref": "#/components/schemas/Page"})}},
        {"Page": {"type": "array"}},
    )
    assert Violation("rest-list-shape", "GET /api/v1/things") in found


def test_a_new_limit_without_maximum_fails() -> None:
    """Every `limit`, on a list or not, has a maximum."""
    limit = {
        "name": "limit",
        "in": "query",
        "schema": {"anyOf": [{"type": "integer"}, {"type": "null"}], "default": 20},
    }
    found = _rest({"/api/v1/search": {"get": _get({"type": "object"}, [limit])}})
    assert found == {Violation("rest-limit-maximum", "GET /api/v1/search")}


def test_a_limit_capped_inside_any_of_passes() -> None:
    """A nullable `limit` carries its cap on the integer branch."""
    limit = {
        "name": "limit",
        "in": "query",
        "schema": {"anyOf": [{"type": "integer", "maximum": 1000}, {"type": "null"}]},
    }
    assert _rest({"/api/v1/result": {"get": _get({"type": "object"}, [limit])}}) == set()


def test_a_next_cursor_header_fails() -> None:
    """The cursor is in the body, never in `X-Next-Cursor`."""
    operation = _get(_PAGE, [_PAGE_LIMIT, _CURSOR])
    operation["responses"]["200"]["headers"] = {"X-Next-Cursor": {"schema": {"type": "string"}}}
    described = _get(_PAGE, [_PAGE_LIMIT, _CURSOR])
    described["description"] = "The cursor of the next page is in the `X-Next-Cursor` header."
    found = _rest({"/api/v1/a": {"get": operation}, "/api/v1/b": {"get": described}})
    assert found == {
        Violation("rest-next-cursor-header", "GET /api/v1/a"),
        Violation("rest-next-cursor-header", "GET /api/v1/b"),
    }


def test_a_new_upper_case_enum_fails() -> None:
    """A new enum is lower snake_case; the seven named UPPER ones and their kin stay."""
    schemas = {
        "Role": {"type": "string", "enum": ["VIEWER", "ADMIN"]},
        "Colour": {"type": "string", "enum": ["DARK_BLUE"]},
        "Thing": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["TABLE", "VIEW"]},
                "owner": {"type": "string", "enum": ["USER", "SERVICE_ACCOUNT"]},
                "marker": {"anyOf": [{"enum": ["cert-authority"]}, {"type": "null"}]},
                "style": {"type": "string", "enum": ["plain", "sqlite-file"]},
            },
        },
    }
    thing = {
        "type": "object",
        "properties": {
            "role": {"$ref": "#/components/schemas/Role"},
            "colour": {"$ref": "#/components/schemas/Colour"},
            "thing": {"$ref": "#/components/schemas/Thing"},
        },
    }
    found = _rest({"/api/v1/things/{name}": {"get": _get(thing)}}, schemas)
    assert found == {
        Violation("rest-enum-case", "GET /api/v1/things/{} 200.colour"),
        Violation("rest-enum-case", "GET /api/v1/things/{} 200.thing.style"),
    }


def test_an_enum_no_route_uses_is_not_checked() -> None:
    """Only what a route sends or accepts is a value of the API."""
    assert _rest({}, {"Colour": {"type": "string", "enum": ["DARK_BLUE"]}}) == set()


def test_an_enum_in_a_request_body_is_named_by_its_route() -> None:
    """A body's enum is placed by route and property, never by the schema's name."""
    body = {
        "requestBody": {
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/ThingCreate"}}
            }
        },
        "responses": {"201": {"description": "Created"}},
    }
    schemas = {
        "ThingCreate": {
            "type": "object",
            "properties": {"kinds": {"type": "array", "items": {"enum": ["sqlite-file"]}}},
        }
    }
    found = _rest({"/api/v1/things": {"post": body}}, schemas)
    assert found == {Violation("rest-enum-case", "POST /api/v1/things body.kinds[]")}


def test_an_enum_of_a_query_parameter_is_named_by_its_route() -> None:
    """A parameter's enum is placed by route and parameter."""
    sort = {"name": "sort", "in": "query", "schema": {"enum": ["NAME"]}}
    found = _rest({"/api/v1/x": {"get": _get({"type": "object"}, [sort])}})
    assert found == {Violation("rest-enum-case", "GET /api/v1/x ?sort")}


def test_a_sort_or_order_without_an_enum_fails() -> None:
    """A query parameter with a closed set of values declares it."""
    sort = {"name": "sort", "in": "query", "schema": {"type": "string"}}
    order = {"name": "order", "in": "query", "schema": {"$ref": "#/components/schemas/Order"}}
    found = _rest(
        {"/api/v1/x": {"get": _get({"type": "object"}, [sort, order])}},
        {"Order": {"type": "string", "enum": ["asc", "desc"]}},
    )
    assert found == {Violation("rest-closed-query-enum", "GET /api/v1/x ?sort")}


def test_a_route_is_keyed_without_the_names_of_its_parameters() -> None:
    """Renaming a path parameter is not breaking, so the place keeps its name."""
    deleting = {"responses": {"200": {"description": "OK"}}}
    found = _rest({"/api/v1/environments/{name}/x/{id}": {"delete": deleting}})
    assert found == {Violation("rest-delete-204", "DELETE /api/v1/environments/{}/x/{}")}


def test_a_delete_whose_204_declares_a_body_fails() -> None:
    """204 means no body."""
    deleting = {"responses": {"204": {"content": {"application/json": {"schema": {}}}}}}
    found = _rest({"/api/v1/a": {"delete": deleting}})
    assert found == {Violation("rest-delete-204", "DELETE /api/v1/a")}


def test_a_delete_that_answers_200_fails() -> None:
    """A delete answers 204 and no body."""
    deleting = {"responses": {"200": {"description": "OK"}}}
    fine = {"responses": {"204": {"description": "Gone"}}}
    found = _rest({"/api/v1/a": {"delete": deleting}, "/api/v1/b": {"delete": fine}})
    assert found == {Violation("rest-delete-204", "DELETE /api/v1/a")}


def test_only_the_delete_of_an_artifact_version_may_answer_200() -> None:
    """It says what it freed and kept; the exception is that route alone, not its neighbours."""
    deleting = {"responses": {"200": {"description": "OK"}}}
    version = "/api/v1/environments/{env}/namespaces/{path}/artifacts/{name}/versions/{version}"
    neighbours = [version.replace("artifacts", "models"), version.rsplit("/", 2)[0]]
    found = _rest({path: {"delete": deleting} for path in [version, *neighbours]})
    assert found == {
        Violation("rest-delete-204", "DELETE " + re.sub(r"{\w+}", "{}", path))
        for path in neighbours
    }


def test_an_error_body_without_a_code_fails() -> None:
    """Every error schema carries `code`."""
    operation = _get({"type": "object"})
    operation["responses"]["404"] = {
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorOut"}}}
    }
    operation["responses"]["422"] = {
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Invalid"}}}
    }
    schemas = {
        "ErrorOut": {"properties": {"detail": {}, "code": {}}, "required": ["detail", "code"]},
        "Invalid": {"properties": {"detail": {}}},
    }
    found = _rest({"/api/v1/x": {"get": operation}}, schemas)
    assert found == {Violation("rest-error-code", "GET /api/v1/x 422")}


def test_an_error_answer_without_a_json_body_is_not_checked() -> None:
    """Only a JSON error body can carry `code`."""
    operation = _get({"type": "object"})
    operation["responses"]["404"] = {"description": "Not found"}
    assert _rest({"/api/v1/x": {"get": operation}}) == set()


def test_routes_outside_the_platform_api_and_deprecated_ones_are_not_checked() -> None:
    """The Iceberg REST routes follow their own specification; a deprecated route is going."""
    old = _get({"type": "array"})
    old["deprecated"] = True
    found = _rest({"/v1/config": {"get": _get({"type": "array"})}, "/api/v1/old": {"get": old}})
    assert found == set()


def _sdk(items: dict) -> set[Violation]:
    """Find the SDK violations of a snapshot.

    Parameters
    ----------
    items
        The snapshot's items.

    Returns
    -------
    set[Violation]
        The violations.
    """
    return set(sdk_violations({"surface": "sdk", "items": items}))


def _param(
    name: str,
    kind: str = "positional or keyword",
    *,
    required: bool = True,
    default: str = "None",
) -> dict:
    """Build a parameter.

    Parameters
    ----------
    name
        Its name.
    kind
        Its kind.
    required
        Whether it is required.
    default
        Its default as the snapshot writes it, when it is not required.

    Returns
    -------
    dict
        The parameter.
    """
    more = {} if required else {"default": default}
    return {"kind": kind, "name": name, "required": required, **more}


def _method(*parameters: dict, **more: object) -> dict:
    """Build a method.

    Parameters
    ----------
    *parameters
        Its parameters.
    **more
        Further entries, such as ``deprecated``.

    Returns
    -------
    dict
        The method.
    """
    return {"kind": "method", "parameters": list(parameters), **more}


def test_a_new_list_page_method_fails() -> None:
    """Paging is `list` and `iter`; `list_page`, `list_all` and `iter_all` are not."""
    found = _sdk(
        {
            "lakana.Client.things.list": _method(),
            "lakana.Client.things.iter": _method(),
            "lakana.Client.things.list_uploads": _method(),
            "lakana.Client.things.list_page": _method(),
            "lakana.Client.things.list_all_page": _method(),
            "lakana.Client.things.iter_all": _method(),
        }
    )
    assert found == {
        Violation("sdk-paging-name", "lakana.Client.things.list_page"),
        Violation("sdk-paging-name", "lakana.Client.things.list_all_page"),
        Violation("sdk-paging-name", "lakana.Client.things.iter_all"),
    }


_KEYWORD = "keyword only"


@pytest.mark.parametrize(
    "parameters",
    [
        [_param("name")],
        [_param("environment"), _param("name")],
        [_param("environment", required=False), _param("limit", _KEYWORD, required=False)],
        # A filter of a call about the whole instance.
        [
            _param("since", _KEYWORD, required=False),
            _param("environment", _KEYWORD, required=False),
        ],
        [_param("env"), _param("name")],
        # Everything by keyword: there is no first.
        [_param("role", _KEYWORD), _param("environment", _KEYWORD)],
    ],
)
def test_an_environment_first_or_as_a_filter_passes(parameters: list[dict]) -> None:
    """The signature says that no environment is needed, or that nothing has a position."""
    assert _sdk({"lakana.Client.a.do": _method(*parameters)}) == set()


@pytest.mark.parametrize(
    "parameters",
    [
        [_param("name"), _param("environment")],
        [_param("name"), _param("environment", required=False)],
        [_param("name"), _param("environment", _KEYWORD)],
        [_param("environment", _KEYWORD), _param("name", "positional only")],
        # The id needs an environment, or the method picks one: neither is a filter.
        [_param("run_id"), _param("environment", _KEYWORD, required=False)],
        [
            _param("run_id"),
            _param("environment", _KEYWORD, required=False, default="'dev'"),
        ],
        [_param("environment", _KEYWORD, required=False, default="'dev'")],
        [_param("name"), _param("env")],
        [_param("name"), _param("environment_name", _KEYWORD, required=False)],
    ],
)
def test_an_environment_that_is_not_first_and_no_filter_fails(parameters: list[dict]) -> None:
    """A new method whose id lives in an environment takes the environment first."""
    key = "lakana.Client.new.get"
    assert _sdk({key: _method(*parameters)}) == {Violation("sdk-environment-first", key)}


def test_an_optional_environment_after_an_id_passes_only_where_the_route_takes_a_filter() -> None:
    """In the query it narrows the answer; in the path, the id lives in it; else nobody knows."""
    environment = {"name": "environment", "in": "query"}
    paths = {
        "/api/v1/people/{name}/rights": {"get": {"parameters": [environment]}},
        "/api/v1/environments/{env}/runs/{run_id}": {
            "get": {"parameters": [{"name": "env", "in": "path"}]}
        },
        "/api/v1/environments/{env}/jobs/{name}": {
            "get": {"parameters": [{"name": "env", "in": "path"}, environment]}
        },
    }
    routes = """
    "people.rights": Route("GET", "/api/v1/people/{name}/rights"),
    "runs.get": Route(
        "GET", "/api/v1/environments/{env}/runs/{run_id}"
    ),
    "jobs.get": Route("GET", "/api/v1/environments/{env}/jobs/{name}"),
    """
    method = _method(_param("name"), _param("environment", _KEYWORD, required=False))
    names = ("people.rights", "runs.get", "jobs.get", "without.route")
    items = {f"lakana.Client.{name}": method for name in names}
    found = violations_in(
        _api(paths), {"surface": "sdk", "items": items}, {"surface": "cli", "items": {}}, routes
    )
    assert {v for v in found if v.rule.startswith("sdk-")} == {
        Violation("sdk-environment-first", f"lakana.Client.{name}") for name in names[1:]
    }


def test_an_optional_positional_parameter_fails() -> None:
    """Every optional parameter is keyword-only; an optional environment may stay first."""
    found = _sdk(
        {
            "lakana.Client.a.list": _method(
                _param("environment", required=False),
                _param("limit", required=False),
                _param("cursor", "keyword only", required=False),
                {"kind": "**kwargs", "name": "options", "required": False},
            )
        }
    )
    assert found == {Violation("sdk-optional-keyword-only", "lakana.Client.a.list(limit)")}


def test_the_methods_of_a_returned_object_follow_the_rules_too() -> None:
    """What the client returns, such as a query's handle, is called like the client."""
    wait = _method(_param("timeout", required=False), _param("on_update", _KEYWORD, required=False))
    key = "lakana.types.QueryRun.wait"
    assert _sdk({key: wait}) == {Violation("sdk-optional-keyword-only", f"{key}(timeout)")}


def test_only_live_methods_are_checked() -> None:
    """Functions of the documented modules and deprecated methods are left alone."""
    marker = {"since": "2026-12-07", "removed_in": "1.0.0", "instead": "list"}
    found = _sdk(
        {
            "lakana.ml.check": {"kind": "function", "parameters": [_param("x", required=False)]},
            "lakana.Client.a.list_page": _method(deprecated=marker),
            "data class Thing": {"kind": "data class", "fields": []},
        }
    )
    assert found == set()


def _cli(items: dict) -> set[Violation]:
    """Find the CLI violations of a snapshot.

    Parameters
    ----------
    items
        The snapshot's items.

    Returns
    -------
    set[Violation]
        The violations.
    """
    return set(cli_violations({"surface": "cli", "items": items}))


def _command(*spellings: list[str], **more: object) -> dict:
    """Build a command.

    Parameters
    ----------
    *spellings
        The spellings of each of its options.
    **more
        Further entries, such as ``deprecated``.

    Returns
    -------
    dict
        The command.
    """
    options = [{"default": None, "required": False, "spellings": s} for s in spellings]
    return {"arguments": [], "kind": "command", "options": options, **more}


_GROUP = {"arguments": [], "kind": "group", "options": []}


def test_a_new_show_and_get_pair_fails() -> None:
    """A group shows one object with `show`; `get` is not a verb of the set."""
    found = _cli(
        {
            "lakana thing": _GROUP,
            "lakana thing show": _command(),
            "lakana thing get": _command(),
            "lakana thing set-owner": _command(),
            "lakana thing revoke": _command(),
            "lakana thing frobnicate": _command(),
            "lakana login": _command(),
        }
    )
    assert found == {
        Violation("cli-verb", "lakana thing get"),
        Violation("cli-verb", "lakana thing frobnicate"),
    }


def test_a_named_view_belongs_to_its_object() -> None:
    """`table health` is a view the conventions name; `health` of anything else is not."""
    found = _cli(
        {
            "lakana table": _GROUP,
            "lakana table health": _command(),
            "lakana thing": _GROUP,
            "lakana thing health": _command(),
        }
    )
    assert found == {Violation("cli-verb", "lakana thing health")}


def test_a_new_plural_group_fails() -> None:
    """Groups are singular, but for `runs` and `deploys`."""
    found = _cli(
        {
            "lakana runs": _GROUP,
            "lakana deploys": _GROUP,
            "lakana access": _GROUP,
            "lakana ns": _GROUP,
            "lakana status": _GROUP,
            "lakana things": _GROUP,
            "lakana thing versions": _GROUP,
        }
    )
    assert found == {
        Violation("cli-singular-group", "lakana things"),
        Violation("cli-singular-group", "lakana thing versions"),
    }


def test_a_new_short_flag_fails() -> None:
    """No short forms."""
    found = _cli({"lakana thing": _GROUP, "lakana thing list": _command(["--out-file", "-o"])})
    assert found == {Violation("cli-short-flag", "lakana thing list -o")}


def test_a_second_spelling_of_a_concept_fails() -> None:
    """`--env`, `--repo`, `--namespace` and `--output-file`, one spelling each."""
    found = _cli(
        {
            "lakana thing": _GROUP,
            "lakana thing list": _command(["--environment"], ["--repository"], ["--ns"], ["--out"]),
            "lakana thing show": _command(
                ["--env"], ["--repo"], ["--namespace"], ["--output-file"]
            ),
        }
    )
    assert found == {
        Violation("cli-flag-spelling", f"lakana thing list {flag}")
        for flag in ("--environment", "--repository", "--ns", "--out")
    }


def test_deprecated_commands_and_options_are_not_checked() -> None:
    """A deprecated alias is the old form kept working; it is not a new violation."""
    marker = {"since": "2026-12-07", "removed_in": "1.0.0", "instead": "show"}
    old_option = {"default": None, "required": False, "spellings": ["-o"], "deprecated": marker}
    found = _cli(
        {
            "lakana thing": _GROUP,
            "lakana thing get": _command(deprecated=marker),
            "lakana thing show": {"arguments": [], "kind": "command", "options": [old_option]},
        }
    )
    assert found == set()


def test_every_rule_has_a_sentence() -> None:
    """A failure says what each rule asks, so the fix is clear."""
    names = {
        v.rule
        for v in violations_in(
            _api({"/api/v1/x": {"get": _get({"type": "array"})}}),
            {"surface": "sdk", "items": {"lakana.Client.a.iter_all": _method()}},
            {"surface": "cli", "items": {"lakana things": _GROUP}},
            "",
        )
    }
    assert names <= set(RULES)
    assert all(RULES[name].endswith(".") for name in RULES)


def _write_inputs(root: Path, paths: dict | None = None) -> None:
    """Write an API and two empty snapshots under `root`.

    Parameters
    ----------
    root
        The scratch repository.
    paths
        The API's paths.
    """
    (root / "docs/site/reference").mkdir(parents=True, exist_ok=True)
    (root / "docs/contract").mkdir(parents=True, exist_ok=True)
    (root / "scripts").mkdir(exist_ok=True)
    (root / "packages/lakana/src/lakana").mkdir(parents=True, exist_ok=True)
    (root / SDK_ROUTES).write_text("ROUTES = {}\n")
    (root / "docs/site/reference/openapi.json").write_text(json.dumps(_api(paths or {})))
    (root / "docs/contract/sdk.json").write_text(json.dumps({"surface": "sdk", "items": {}}))
    (root / "docs/contract/cli.json").write_text(json.dumps({"surface": "cli", "items": {}}))


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("docs/site/reference/openapi.json", None),
        (SDK_ROUTES, None),
        ("docs/contract/cli.json", "{not json"),
        ("docs/contract/cli.json", '{"surface": "cli"}'),
    ],
)
def test_a_missing_or_malformed_input_is_one_line_naming_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, text: str | None
) -> None:
    """No traceback: one `::error::` line that names the file."""
    _write_inputs(tmp_path)
    if text is None:
        (tmp_path / name).unlink()
    else:
        (tmp_path / name).write_text(text)
    assert main([], root=tmp_path) == 1
    lines = capsys.readouterr().err.strip().splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("::error::")
    assert name in lines[0]


def test_a_broken_rule_fails_with_the_place_and_what_the_rule_asks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`main` exits 1 with a line per violation, and 0 once the surface follows the rule."""
    _write_inputs(tmp_path)
    assert main([], root=tmp_path) == 0
    snapshot = tmp_path / "docs/contract/cli.json"
    snapshot.write_text(json.dumps({"surface": "cli", "items": {"lakana things": _GROUP}}))
    capsys.readouterr()

    assert main([], root=tmp_path) == 1
    (line,) = capsys.readouterr().err.strip().splitlines()
    assert line.startswith("::error::lakana things: cli-singular-group.")
    assert RULES["cli-singular-group"] in line


def test_the_committed_surfaces_follow_every_rule() -> None:
    """The API and the snapshots in the repository break no rule."""
    assert main([], root=ROOT) == 0


@pytest.mark.parametrize("rule", sorted(RULES))
def test_every_rule_is_described_in_the_conventions(rule: str) -> None:
    """`docs/agent/conventions.md` names every rule the script checks."""
    conventions = (ROOT / "docs/agent/conventions.md").read_text(encoding="utf-8")
    assert f"`{rule}`" in conventions


def test_compare_is_a_domain_verb() -> None:
    """`lakana model compare` puts versions of one model side by side; the conventions list it."""
    found = _cli({"lakana model": _GROUP, "lakana model compare": _command(["--env"])})
    assert found == set()
    verbs = " ".join((ROOT / "docs" / "agent" / "conventions.md").read_text().split())
    assert "`compare` (versions of one model side by side: `lakana model compare`)" in verbs


@pytest.mark.parametrize("word", sorted(DOMAIN_VERBS | NAMED_VIEWS))
def test_every_other_word_is_named_in_the_conventions(word: str) -> None:
    """A verb or a view beside the five is allowed only where the conventions list it."""
    conventions = " ".join((ROOT / "docs/agent/conventions.md").read_text("utf-8").split())
    assert f"`{word}`" in conventions
