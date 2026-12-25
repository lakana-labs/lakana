"""Hold every new public surface to the house rules: a ratchet over the API and the snapshots.

The house rules (``docs/agent/conventions.md``, "Public surfaces: house rules") say how a route,
an SDK method and a CLI command are shaped. This script reads the committed REST API
(``docs/site/reference/openapi.json``) and the contract snapshots of the SDK and the CLI
(``docs/contract/sdk.json``, ``docs/contract/cli.json``), with the SDK's table of routes
(``packages/lakana/src/lakana/_routes.py``), finds every place that breaks a rule it can check, and
compares them with ``scripts/house-rules-baseline.json``, the places that broke a rule when the
ratchet was added. It fails on:

- a violation the baseline does not hold: a new surface breaks a rule;
- an entry of the baseline that is no longer a violation: lower the baseline in the same pull
  request (``--update``), so the room is not spent by the next change;
- with ``--base``, an entry the base branch's baseline did not hold: the baseline only shrinks.

The baseline is the work list of M12 phase 2, which empties it. A deprecated route, method,
command or option is not checked: it is the old form kept working until v1.0.0.

Usage: ``python3 scripts/house_rules.py [--base BASE_BASELINE] [--update]``. The script uses only
the standard library, so CI runs it without installing the project.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "scripts/house-rules-baseline.json"
OPENAPI = "docs/site/reference/openapi.json"
SDK_SNAPSHOT = "docs/contract/sdk.json"
CLI_SNAPSHOT = "docs/contract/cli.json"
SDK_ROUTES = "packages/lakana/src/lakana/_routes.py"
REGENERATE = "uv run python scripts/generate_reference.py"
UPDATE_COMMAND = "uv run python scripts/house_rules.py --update"
CONVENTIONS = 'docs/agent/conventions.md, "Public surfaces: house rules"'

RULES = {
    "rest-list-shape": "A list answers {items, next_cursor}, never a bare array.",
    "rest-list-cursor": "A list takes ?cursor=.",
    "rest-list-limit": "A list takes ?limit=, defaulting to 100 and capped at 1,000.",
    "rest-limit-maximum": "Every ?limit= has a maximum (1,000 on a list).",
    "rest-next-cursor-header": "The next cursor is in the body, never in an X-Next-Cursor header.",
    "rest-enum-case": (
        "Every value is lower snake_case, outside the seven UPPER enums the conventions name."
    ),
    "rest-closed-query-enum": "A ?sort= or ?order= declares its values as an enum.",
    "rest-delete-204": (
        "A delete answers 204 and no body; only an artifact version's answers what it freed."
    ),
    "rest-error-code": "Every error body carries a code.",
    "sdk-paging-name": "Paging is list() and iter(); no list_page, list_all or iter_all.",
    "sdk-environment-first": (
        "A method's environment is its first parameter, by position; only a filter, or a call "
        "given wholly by keyword, takes it by keyword."
    ),
    "sdk-optional-keyword-only": "Every optional parameter but the environment is keyword-only.",
    "cli-verb": (
        "A command's verb is list, show, create, update or delete, or a domain verb or a named "
        "view the conventions list."
    ),
    "cli-singular-group": "A group is singular; runs and deploys are the only plural ones.",
    "cli-flag-spelling": "One spelling per concept: --env, --repo, --namespace, --output-file.",
    "cli-short-flag": "No short forms of a flag.",
}
"""Each rule the ratchet checks, as the failure states it."""

UPPER_ENUMS = {"Action", "AuditEventFilter", "AuditEventType", "Role", "SecurableKind"}
"""The named UPPER_SNAKE enums of the upper-case exception (decision D7)."""

UPPER_FAMILIES = (
    frozenset({"TABLE", "EXTERNAL", "VIEW", "ARTIFACT"}),
    frozenset({"USER", "SERVICE_ACCOUNT"}),
)
"""The table kind and the principal type, which the schemas repeat inline (`OwnerOut.kind`,
`TableOut.kind`, ...). A value added to either stays UPPER and is added here."""

KEPT_VALUES = {"cert-authority"}
"""Values that keep their spelling: ``cert-authority`` is OpenSSH's own word."""

DELETES_WITH_AN_ANSWER = {
    "DELETE /api/v1/environments/{}/namespaces/{}/artifacts/{}/versions/{}",
}
"""The deletes that keep 200 and a body, by route. An artifact version's answer says which files it
freed and which it kept and why, facts no other route has once the version is deleted."""

NOT_LISTS = {
    "GET /api/v1/environments/{}/orphaned-locations": (
        "a report over a walk of the storage: each request walks it again, so there is no order "
        "to page through"
    ),
    "POST /api/v1/environments/{}/connection-tests": (
        "an action that queues work: its limit is how many tests one request may start"
    ),
}
"""The routes whose answer looks like a list and is none, each with its reason. They are outside the
list rules; a ``limit`` they take still declares a maximum."""

CLOSED_QUERY_PARAMETERS = {"sort", "order"}

VERBS = {"list", "show", "create", "update", "delete"}
DOMAIN_VERBS = {
    "revoke",
    "withdraw",
    "deactivate",
    "end",
    "cancel",
    "resume",
    "rename",
    "undrop",
    "test",
    "issue",
    "mint",
    "add-member",
    "remove-member",
    "pause",
    "history",
    "compare",
    "abort",
    "append",
    "apply",
    "bind",
    "create-external",
    "deploy-key",
    "describe",
    "disable",
    "download",
    "enable",
    "export",
    "init",
    "maintain",
    "mark-rotated",
    "merge",
    "notify-test",
    "plan",
    "protect",
    "purge",
    "rebuild",
    "replace",
    "reset",
    "restore",
    "rotate",
    "run",
    "start",
    "stop",
    "submit",
    "unlink-provider",
    "unprotect",
    "upload",
    "use",
    "wait",
}
"""The domain verbs ``conventions.md`` lists; ``set-*`` is the one family."""

NAMED_VIEWS = {
    "access explain",
    "access grants",
    "access status",
    "check rows",
    "ci-trust explain",
    "env orphaned-locations",
    "env retention",
    "env storage",
    "env usage",
    "graph impact",
    "graph join-path",
    "graph lineage",
    "graph neighbours",
    "group members",
    "job notification",
    "query result",
    "query status",
    "repo host-keys",
    "runs failed",
    "runs logs",
    "scheduler status",
    "server status",
    "sign-in settings",
    "sign-in setup-link",
    "table definition",
    "table expiring",
    "table health",
    "table lineage",
    "table preview",
    "table references",
    "table retention",
}
"""The commands that show one named part of an object, by the words after ``lakana``, as
``conventions.md`` lists them. A new one is added there first."""

PLURAL_GROUPS = {"lakana runs", "lakana deploys"}
SINGULAR_ENDING_IN_S = {"ns"}
"""Group names that end in an ``s`` but are singular (``ns``: a namespace)."""

OTHER_SPELLINGS = {
    "--environment": "--env",
    "--repository": "--repo",
    "--ns": "--namespace",
    "--out": "--output-file",
}
"""A second spelling of a concept, and the spelling the rule keeps."""

_SNAKE = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)*$")
_PATH_PARAMETER = re.compile(r"\{[^}]*\}")
"""A path parameter; written ``{}`` in every key, as ``openapi_diff.py`` compares paths."""
_SHORT_FLAG = re.compile(r"^-[^-]")
_METHODS = ("get", "put", "post", "delete", "patch", "head", "options")
_POSITIONAL = {"positional or keyword", "positional only"}
_VARIADIC = {"*args", "**kwargs"}

Json = Mapping[str, Any]


@dataclass(frozen=True, order=True)
class Violation:
    """One place that breaks a house rule.

    Parameters
    ----------
    rule
        The rule's name, a key of `RULES`.
    where
        The place: a route (``GET /api/v1/runs``), a schema (``schema Thing.kind``), an SDK
        method, a command or a command and an option.
    """

    rule: str
    where: str

    def __str__(self) -> str:
        """Name the place, the rule and what the rule asks.

        Returns
        -------
        str
            ``where: rule. What the rule asks.``
        """
        return f"{self.where}: {self.rule}. {RULES[self.rule]}"


def _resolve(document: Json, schema: Json) -> Json:
    """Follow a schema's ``$ref`` to the schema it names.

    Parameters
    ----------
    document
        The OpenAPI document.
    schema
        A schema, maybe a reference.

    Returns
    -------
    Mapping
        The schema it names.
    """
    seen = 0
    while "$ref" in schema and seen < 32:
        name = str(schema["$ref"]).rsplit("/", 1)[-1]
        schema = document.get("components", {}).get("schemas", {}).get(name, {})
        seen += 1
    return schema


def _branches(document: Json, schema: Json) -> list[Json]:
    """List a schema and the branches of its ``anyOf``/``oneOf``, references followed.

    Parameters
    ----------
    document
        The OpenAPI document.
    schema
        The schema.

    Returns
    -------
    list[Mapping]
        The schema first, then each branch.
    """
    resolved = _resolve(document, schema)
    branches = [resolved]
    for key in ("anyOf", "oneOf"):
        branches += [_resolve(document, branch) for branch in resolved.get(key, [])]
    return branches


def _first(document: Json, parameter: Json, key: str) -> object:
    """Read a keyword of a parameter's schema, from the schema or one of its branches.

    Parameters
    ----------
    document
        The OpenAPI document.
    parameter
        The parameter.
    key
        The keyword, such as ``maximum`` or ``default``.

    Returns
    -------
    object
        Its first value, or ``None``.
    """
    if parameter.get(key) is not None:
        return parameter[key]
    for branch in _branches(document, parameter.get("schema", {})):
        if branch.get(key) is not None:
            return branch[key]
    return None


def _answer(document: Json, operation: Json) -> Json | None:
    """Find the JSON schema of an operation's success answer.

    Parameters
    ----------
    document
        The OpenAPI document.
    operation
        The operation.

    Returns
    -------
    Mapping or None
        The schema, references followed; ``None`` without a JSON answer.
    """
    for status in sorted(operation.get("responses", {})):
        if status.startswith("2"):
            content = operation["responses"][status].get("content", {})
            if "application/json" in content:
                return _resolve(document, content["application/json"].get("schema", {}))
    return None


def _array_properties(document: Json, answer: Json) -> list[str]:
    """Name the properties of an object answer that hold an array.

    Parameters
    ----------
    document
        The OpenAPI document.
    answer
        The answer's schema.

    Returns
    -------
    list[str]
        The names, in order.
    """
    return [
        name
        for name, prop in answer.get("properties", {}).items()
        if any(branch.get("type") == "array" for branch in _branches(document, prop))
    ]


def _list_shape(
    document: Json, operation: Json, route: str, query: Mapping[str, Json]
) -> tuple[bool, bool]:
    """Tell whether an operation answers a list, and whether in the list shape.

    A list is a bare array, an object with an ``items`` array, or, on a GET, an object that
    holds an array under the collection's own name (``{"orphans": [...]}`` on ``/orphans``) or
    holds exactly one array beside a sign of paging (a ``limit`` or ``cursor`` parameter, a
    ``next_cursor`` or ``has_more`` field). One object with arrays among its fields (a table
    with its columns, a status with its causes) is not a list, nor is a route in `NOT_LISTS`.

    Parameters
    ----------
    document
        The OpenAPI document.
    operation
        The operation.
    route
        ``METHOD /path``, its parameters written ``{}``.
    query
        Its query parameters by name.

    Returns
    -------
    tuple[bool, bool]
        Whether it is a list, and whether it answers ``{items, next_cursor}``.
    """
    answer = _answer(document, operation)
    if answer is None or route in NOT_LISTS:
        return False, False
    if answer.get("type") == "array":
        return True, False
    properties = answer.get("properties", {})
    items = properties.get("items")
    if items is not None and _resolve(document, items).get("type") == "array":
        return True, "next_cursor" in properties
    if not route.startswith("GET "):
        return False, False
    arrays = _array_properties(document, answer)
    collection = route.rstrip("/").rsplit("/", 1)[-1].replace("-", "_")
    paged = bool({"limit", "cursor"} & set(query) or {"next_cursor", "has_more"} & set(properties))
    return (collection in arrays or (len(arrays) == 1 and paged)), False


def _list_violations(document: Json, operation: Json, route: str) -> Iterator[Violation]:
    """Check the list rules of one operation.

    Parameters
    ----------
    document
        The OpenAPI document.
    operation
        The operation.
    route
        ``METHOD /path``, its parameters written ``{}``.

    Yields
    ------
    Violation
        Each list rule it breaks.
    """
    query = {p["name"]: p for p in operation.get("parameters", []) if p.get("in") == "query"}
    is_list, shaped = _list_shape(document, operation, route, query)
    if is_list and not shaped:
        yield Violation("rest-list-shape", route)
    limit = query.get("limit")
    if is_list:
        if "cursor" not in query:
            yield Violation("rest-list-cursor", route)
        if limit is None or _first(document, limit, "default") != 100:
            yield Violation("rest-list-limit", route)
    if limit is not None:
        maximum = _first(document, limit, "maximum")
        if maximum is None or (is_list and maximum != 1000):
            yield Violation("rest-limit-maximum", route)


def _mentions_next_cursor_header(operation: Json) -> bool:
    """Tell whether an operation sends or describes an ``X-Next-Cursor`` header.

    Parameters
    ----------
    operation
        The operation.

    Returns
    -------
    bool
        Whether a response declares the header or a description names it.
    """
    for response in operation.get("responses", {}).values():
        if any(name.lower() == "x-next-cursor" for name in response.get("headers", {})):
            return True
    texts = [operation.get("description", "")]
    texts += [p.get("description", "") for p in operation.get("parameters", [])]
    return any("x-next-cursor" in text.lower() for text in texts)


def _error_violations(document: Json, operation: Json, route: str) -> Iterator[Violation]:
    """Check that every error answer of an operation carries ``code``.

    Parameters
    ----------
    document
        The OpenAPI document.
    operation
        The operation.
    route
        ``METHOD /path``, its parameters written ``{}``.

    Yields
    ------
    Violation
        One per error answer without a required ``code``, named by route and status (never by
        the schema's name, which may change without breaking anything).
    """
    for status, response in operation.get("responses", {}).items():
        if not status.startswith(("4", "5")):
            continue
        schema = response.get("content", {}).get("application/json", {}).get("schema")
        if schema is None:
            continue
        resolved = _resolve(document, schema)
        if "code" in resolved.get("properties", {}) and "code" in resolved.get("required", []):
            continue
        yield Violation("rest-error-code", f"{route} {status}")


def _closed_query_violations(document: Json, operation: Json, route: str) -> Iterator[Violation]:
    """Check that ``sort`` and ``order`` declare their values.

    Parameters
    ----------
    document
        The OpenAPI document.
    operation
        The operation.
    route
        ``METHOD /path``.

    Yields
    ------
    Violation
        One per such parameter without an enum.
    """
    for parameter in operation.get("parameters", []):
        if parameter.get("in") != "query" or parameter.get("name") not in CLOSED_QUERY_PARAMETERS:
            continue
        if not any("enum" in b for b in _branches(document, parameter.get("schema", {}))):
            yield Violation("rest-closed-query-enum", f"{route} ?{parameter['name']}")


def _enum_allowed(values: Sequence[object]) -> bool:
    """Tell whether an enum's values follow the casing rule.

    Parameters
    ----------
    values
        The enum's values.

    Returns
    -------
    bool
        Whether every value is lower snake_case or one of the upper-case families. The named
        UPPER enums are never reached: `_enums` does not follow a reference to them.
    """
    strings = {v for v in values if isinstance(v, str)}
    if strings and any(strings <= family for family in UPPER_FAMILIES):
        return True
    return all(_SNAKE.match(v) or v in KEPT_VALUES for v in strings)


_NOT_SCHEMAS = {"enum", "const", "default", "example", "examples", "description", "title"}


def _enums(
    document: Json, node: object, place: str, seen: frozenset[str] = frozenset()
) -> Iterator[tuple[str, Sequence[object]]]:
    """Walk a schema, references followed, for every enum, with the place it is at.

    Parameters
    ----------
    document
        The OpenAPI document.
    node
        The schema.
    place
        Its place so far, such as ``GET /api/v1/things/{} 200``.
    seen
        The component schemas already on the way here, so a recursive one ends.

    Yields
    ------
    tuple[str, Sequence]
        The place (properties joined with dots, ``[]`` for an array's items) and the values.
        The place names no component schema, so renaming one moves nothing.
    """
    if isinstance(node, list):
        for child in node:
            yield from _enums(document, child, place, seen)
        return
    if not isinstance(node, Mapping):
        return
    if isinstance(node.get("$ref"), str):
        name = node["$ref"].rsplit("/", 1)[-1]
        if name not in UPPER_ENUMS and name not in seen:
            target = document.get("components", {}).get("schemas", {}).get(name, {})
            yield from _enums(document, target, place, seen | {name})
        return
    if isinstance(node.get("enum"), list):
        yield place, node["enum"]
    for key, child in node.items():
        if key == "properties" and isinstance(child, Mapping):
            for name, prop in child.items():
                yield from _enums(document, prop, f"{place}.{name}", seen)
        elif key == "items":
            yield from _enums(document, child, f"{place}[]", seen)
        elif key not in _NOT_SCHEMAS:
            yield from _enums(document, child, place, seen)


def _enum_violations(document: Json, operation: Json, route: str) -> Iterator[Violation]:
    """Check the casing of every value an operation accepts or sends.

    Parameters
    ----------
    document
        The OpenAPI document.
    operation
        The operation.
    route
        ``METHOD /path``, its parameters written ``{}``.

    Yields
    ------
    Violation
        One per place: ``?name`` for a query parameter, ``body`` for the request, the status
        for an answer, each followed by the properties that lead to the enum.
    """
    places: list[tuple[str, object]] = []
    path_index = 0
    for parameter in operation.get("parameters", []):
        where = parameter.get("in")
        if where == "query":
            label = f"?{parameter.get('name')}"
        elif where == "path":
            path_index += 1
            label = f"path parameter {path_index}"
        else:
            label = f"{where} {parameter.get('name')}"
        places.append((f"{route} {label}", parameter.get("schema", {})))
    for media in operation.get("requestBody", {}).get("content", {}).values():
        places.append((f"{route} body", media.get("schema", {})))
    for status, response in operation.get("responses", {}).items():
        for media in response.get("content", {}).values():
            places.append((f"{route} {status}", media.get("schema", {})))
    for start, schema in places:
        for place, values in _enums(document, schema, start):
            if not _enum_allowed(values):
                yield Violation("rest-enum-case", place)


def _operations(document: Json) -> Iterator[tuple[str, Json]]:
    """List the platform API's live operations.

    Parameters
    ----------
    document
        The OpenAPI document.

    Yields
    ------
    tuple[str, Mapping]
        ``METHOD /path``, its parameters written ``{}``, and the operation; the Iceberg REST
        routes (outside ``/api/``) and deprecated operations are left out.
    """
    for path, operations in document.get("paths", {}).items():
        if not path.startswith("/api/"):
            continue
        for method in _METHODS:
            operation = operations.get(method)
            if operation is not None and not operation.get("deprecated"):
                yield f"{method.upper()} {_PATH_PARAMETER.sub('{}', path)}", operation


def rest_violations(document: Json) -> Iterator[Violation]:
    """Find the places the REST API breaks a house rule.

    Every place is named by route (``METHOD /path``, its parameters written ``{}`` as
    ``openapi_diff.py`` compares them), so renaming a path parameter or a component schema,
    neither of them breaking, never moves an entry of the baseline.

    Parameters
    ----------
    document
        The OpenAPI document.

    Yields
    ------
    Violation
        Each one, maybe more than once.
    """
    for route, operation in _operations(document):
        yield from _list_violations(document, operation, route)
        if _mentions_next_cursor_header(operation):
            yield Violation("rest-next-cursor-header", route)
        yield from _closed_query_violations(document, operation, route)
        yield from _error_violations(document, operation, route)
        yield from _enum_violations(document, operation, route)
        if route.startswith("DELETE ") and route not in DELETES_WITH_AN_ANSWER:
            responses = operation.get("responses", {})
            statuses = sorted(s for s in responses if s.startswith("2"))
            if statuses != ["204"] or responses["204"].get("content"):
                yield Violation("rest-delete-204", route)


_ROUTE = re.compile(r'"([\w.]+)": Route\(\s*"(\w+)",\s*"([^"]+)"')
"""An entry of the SDK's table of routes: the client's method, the HTTP method and the path."""


def environment_filters(openapi: Json, routes: str) -> set[str]:
    """Find the SDK methods whose route takes the environment only as a query parameter.

    There it narrows the answer; an id that lives in an environment has it in the path. A method
    without an entry of its own name in the table is not found, so it is held to the stricter rule.

    Parameters
    ----------
    openapi
        The OpenAPI document.
    routes
        The source of the SDK's table of routes.

    Returns
    -------
    set[str]
        The methods, as the client reaches them: ``principals.permissions``.
    """
    filters = set()
    for name, method, path in _ROUTE.findall(routes):
        operation = openapi.get("paths", {}).get(path, {}).get(method.lower(), {})
        parameters = operation.get("parameters", [])
        if {p.get("in") for p in parameters if p.get("name") in _ENVIRONMENT_NAMES} == {"query"}:
            filters.add(name)
    return filters


def sdk_violations(snapshot: Json, filters: Collection[str] = ()) -> Iterator[Violation]:
    """Find the places the SDK breaks a house rule.

    The live methods are checked: those reached through ``lakana.Client`` and those of the
    objects it returns, such as a query's handle. The rules are about methods (decisions D10
    and D11), not about the functions of the documented modules.

    Parameters
    ----------
    snapshot
        The SDK's contract snapshot.
    filters
        The methods whose route takes the environment as a filter (`environment_filters`).

    Yields
    ------
    Violation
        Each one.
    """
    for key, item in snapshot.get("items", {}).items():
        if item.get("kind") != "method" or item.get("deprecated"):
            continue
        name = key.rsplit(".", 1)[-1]
        words = name.split("_")
        if words[0] in {"list", "iter"} and len(words) > 1 and {"page", "all"} & set(words[1:]):
            yield Violation("sdk-paging-name", key)
        parameters = [p for p in item.get("parameters", []) if p.get("kind") not in _VARIADIC]
        is_filter = key.removeprefix("lakana.Client.") in filters
        if not _environment_is_well_placed(parameters, is_filter=is_filter):
            yield Violation("sdk-environment-first", key)
        for parameter in parameters:
            optional = not parameter.get("required") and parameter.get("kind") in _POSITIONAL
            if optional and parameter["name"] != "environment":
                yield Violation("sdk-optional-keyword-only", f"{key}({parameter['name']})")


_ENVIRONMENT_NAMES = {"environment", "env", "environment_name"}
"""What a method may call its environment; the rule must not miss one by its spelling."""


def _environment_is_well_placed(parameters: Sequence[Json], *, is_filter: bool) -> bool:
    """Tell whether a method takes its environment where the rule wants it.

    The signature and the route decide, so a new method needs no entry in a list of names. By
    position, the environment comes first. By keyword it stands in two cases. One that defaults
    to ``None`` is a filter: of a call about the whole instance (``audit_events.list``), or, when
    the method needs an id by position, only if its route says so (``principals.permissions``);
    another default would pick an environment for the caller. A required one stands among
    parameters that are all given by keyword (``row_filters.create``), where no order exists.

    Parameters
    ----------
    parameters
        The method's parameters, without ``*args`` and ``**kwargs``.
    is_filter
        Whether the method's route takes the environment only as a query parameter.

    Returns
    -------
    bool
        Whether it does; also for a method without an environment.
    """
    environment = next((p for p in parameters if p["name"] in _ENVIRONMENT_NAMES), None)
    if environment is None:
        return True
    if environment.get("kind") in _POSITIONAL:
        return parameters[0] is environment
    by_position = [p for p in parameters if p.get("kind") in _POSITIONAL]
    if environment.get("required"):
        return not by_position
    needs_an_id = any(p.get("required") for p in by_position)
    return environment.get("default") == "None" and (is_filter or not needs_an_id)


def _plural(word: str) -> bool:
    """Tell whether a group's name reads as a plural.

    Parameters
    ----------
    word
        The last word of the group's path.

    Returns
    -------
    bool
        Whether it ends in an ``s`` that makes a plural.
    """
    if word in SINGULAR_ENDING_IN_S:
        return False
    return word.endswith("s") and not word.endswith(("ss", "us", "is"))


def cli_violations(snapshot: Json) -> Iterator[Violation]:
    """Find the places the command line breaks a house rule.

    Parameters
    ----------
    snapshot
        The CLI's contract snapshot.

    Yields
    ------
    Violation
        Each one.
    """
    for path, item in snapshot.get("items", {}).items():
        kind = item.get("kind")
        if kind not in {"group", "command"} or item.get("deprecated"):
            continue
        words = path.split()
        if kind == "group" and len(words) > 1 and path not in PLURAL_GROUPS and _plural(words[-1]):
            yield Violation("cli-singular-group", path)
        if kind == "command" and len(words) > 2:
            verb = words[-1]
            named = verb.startswith("set-") or " ".join(words[1:]) in NAMED_VIEWS
            if verb not in VERBS | DOMAIN_VERBS and not named:
                yield Violation("cli-verb", path)
        for option in item.get("options", []):
            if option.get("deprecated"):
                continue
            for spelling in option.get("spellings", []):
                if _SHORT_FLAG.match(spelling):
                    yield Violation("cli-short-flag", f"{path} {spelling}")
                elif spelling in OTHER_SPELLINGS:
                    yield Violation("cli-flag-spelling", f"{path} {spelling}")


def violations_in(openapi: Json, sdk: Json, cli: Json, routes: str) -> set[Violation]:
    """Find every violation of the three documents.

    Parameters
    ----------
    openapi
        The OpenAPI document.
    sdk
        The SDK's contract snapshot.
    cli
        The CLI's contract snapshot.
    routes
        The source of the SDK's table of routes.

    Returns
    -------
    set[Violation]
        The violations.
    """
    filters = environment_filters(openapi, routes)
    return {*rest_violations(openapi), *sdk_violations(sdk, filters), *cli_violations(cli)}


def render_baseline(found: set[Violation]) -> str:
    """Write a baseline: each rule's places, sorted, one per line.

    Parameters
    ----------
    found
        The violations.

    Returns
    -------
    str
        The JSON text.
    """
    grouped: dict[str, list[str]] = {}
    for violation in sorted(found):
        grouped.setdefault(violation.rule, []).append(violation.where)
    return json.dumps(grouped, indent=2, ensure_ascii=False) + "\n"


def read_baseline(
    path: Path, name: str | None = None, *, other_rules: bool = False
) -> set[Violation]:
    """Read a baseline.

    Parameters
    ----------
    path
        Its file.
    name
        How a message names the file; defaults to `path`.
    other_rules
        Skip the entries of a rule this script does not know instead of refusing them: the
        base branch's baseline may hold a rule this pull request removes or renames.

    Returns
    -------
    set[Violation]
        Its violations.

    Raises
    ------
    ValueError
        When the file is missing or is not a map from known rules to lists of places, with a
        message that names the file.
    """
    label = name or str(path)
    grouped = dict(_load(path, label))
    for rule, places in list(grouped.items()):
        if not isinstance(places, list) or not all(isinstance(p, str) for p in places):
            raise ValueError(f"{label}: the places of {rule!r} are not a list of strings.")
        if rule not in RULES:
            if not other_rules:
                raise ValueError(f"{label}: {rule!r} is not a rule of scripts/house_rules.py.")
            del grouped[rule]
    return {Violation(rule, where) for rule, places in grouped.items() for where in places}


def shrink(found: set[Violation], baseline: set[Violation]) -> set[Violation]:
    """Drop the entries of a baseline that are fixed; never add one.

    Parameters
    ----------
    found
        Today's violations.
    baseline
        The baseline.

    Returns
    -------
    set[Violation]
        The entries still broken.
    """
    return baseline & found


def check(
    found: set[Violation], baseline: set[Violation], base: set[Violation] | None = None
) -> list[str]:
    """Compare today's violations with the baseline.

    Parameters
    ----------
    found
        Today's violations.
    baseline
        The committed baseline.
    base
        The base branch's baseline, when known.

    Returns
    -------
    list[str]
        One message per problem; none when the ratchet holds.
    """
    problems = [
        f"{violation} Change the new surface to follow the rule ({CONVENTIONS}); a change to "
        "a rule is the maintainer's decision, never an entry in the baseline."
        for violation in sorted(found - baseline)
    ]
    problems += [
        f"{violation.where}: {violation.rule} is fixed. Remove it from {BASELINE} with "
        f"`{UPDATE_COMMAND}`."
        for violation in sorted(baseline - found)
    ]
    if base is not None:
        problems += [
            f"{violation.where}: {violation.rule} was added to {BASELINE}, which may only "
            "shrink. Follow the rule instead and remove the entry."
            for violation in sorted(baseline - base)
        ]
    return problems


def _text(path: Path, name: str) -> str:
    """Read a source file.

    Parameters
    ----------
    path
        The file.
    name
        How a message names it.

    Returns
    -------
    str
        Its text.

    Raises
    ------
    ValueError
        When it cannot be read; the message names it.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"{name}: cannot be read ({error}).") from None


def _load(path: Path, name: str) -> Json:
    """Read a JSON object from a file.

    Parameters
    ----------
    path
        The file.
    name
        How a message names it.

    Returns
    -------
    Mapping
        Its document.

    Raises
    ------
    ValueError
        When the file is missing, is not JSON or holds no JSON object; the message names it.
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"{name}: no such file.") from None
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ValueError(f"{name}: cannot be read as JSON ({error}).") from None
    if not isinstance(document, dict):
        raise ValueError(f"{name}: holds no JSON object.")
    return document


def _snapshot(root: Path, name: str) -> Json:
    """Read a contract snapshot.

    Parameters
    ----------
    root
        The repository's root.
    name
        Its path below `root`.

    Returns
    -------
    Mapping
        The snapshot.

    Raises
    ------
    ValueError
        When it has no ``items`` object; the message names it.
    """
    document = _load(root / name, name)
    if not isinstance(document.get("items"), dict):
        raise ValueError(f'{name}: has no "items" object. Generate it with `{REGENERATE}`.')
    return document


def main(argv: Sequence[str] | None = None, root: Path = ROOT) -> int:
    """Check the committed API and snapshots against the baseline.

    Parameters
    ----------
    argv
        Command-line arguments; ``None`` reads ``sys.argv``.
    root
        The repository's root.

    Returns
    -------
    int
        1 when a problem is found, 0 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--base", help="the base branch's baseline; a missing file is skipped")
    parser.add_argument(
        "--update", action="store_true", help="remove the fixed entries from the baseline"
    )
    args = parser.parse_args(argv)
    baseline_path = root / BASELINE
    try:
        found = violations_in(
            _load(root / OPENAPI, OPENAPI),
            _snapshot(root, SDK_SNAPSHOT),
            _snapshot(root, CLI_SNAPSHOT),
            _text(root / SDK_ROUTES, SDK_ROUTES),
        )
        baseline = read_baseline(baseline_path, BASELINE)
        base = None
        if args.base is not None and Path(args.base).exists():
            base = read_baseline(
                Path(args.base), f"{args.base} (the base branch's baseline)", other_rules=True
            )
    except ValueError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    if args.update:
        baseline = shrink(found, baseline)
        baseline_path.write_text(render_baseline(baseline), encoding="utf-8")
    problems = check(found, baseline, base)
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"The house rules hold: {len(baseline)} known violation(s) in {BASELINE}, none new.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
