"""Hold every new public surface to the house rules: a ratchet over the API and the snapshots.

The house rules (``docs/agent/conventions.md``, "Public surfaces: house rules") say how a route,
an SDK method and a CLI command are shaped. This script reads the committed REST API
(``docs/site/reference/openapi.json``) and the contract snapshots of the SDK and the CLI
(``docs/contract/sdk.json``, ``docs/contract/cli.json``), finds every place that breaks a rule it
can check, and compares them with ``scripts/house-rules-baseline.json``, the places that broke a
rule when the ratchet was added. It fails on:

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
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "scripts/house-rules-baseline.json"
OPENAPI = "docs/site/reference/openapi.json"
SDK_SNAPSHOT = "docs/contract/sdk.json"
CLI_SNAPSHOT = "docs/contract/cli.json"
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
    "rest-delete-204": "A delete answers 204 and no body.",
    "rest-error-code": "Every error body carries a code.",
    "sdk-paging-name": "Paging is list() and iter(); no list_page, list_all or iter_all.",
    "sdk-environment-first": "The environment is a method's first parameter, by position.",
    "sdk-optional-keyword-only": "Every optional parameter but the environment is keyword-only.",
    "cli-verb": (
        "A command's verb is list, show, create, update or delete, or a domain verb the "
        "conventions list."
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
}
"""The domain verbs ``conventions.md`` lists; ``set-*`` is the one family."""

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


def _list_violations(document: Json, operation: Json, route: str) -> Iterator[Violation]:
    """Check the list rules of one operation.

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
        Each list rule it breaks.
    """
    query = {p["name"]: p for p in operation.get("parameters", []) if p.get("in") == "query"}
    answer = _answer(document, operation)
    is_list = False
    if answer is not None:
        items = answer.get("properties", {}).get("items")
        if answer.get("type") == "array":
            is_list = True
            yield Violation("rest-list-shape", route)
        elif items is not None and _resolve(document, items).get("type") == "array":
            is_list = True
            if "next_cursor" not in answer.get("properties", {}):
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
        ``METHOD /path``.

    Yields
    ------
    Violation
        One per error schema without a required ``code``, named by the schema (or by the
        route and status for an inline one).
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
        if "$ref" in schema:
            yield Violation("rest-error-code", f"schema {str(schema['$ref']).rsplit('/', 1)[-1]}")
        else:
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


def _enum_allowed(values: Sequence[Any], schema_name: str | None) -> bool:
    """Tell whether an enum's values follow the casing rule.

    Parameters
    ----------
    values
        The enum's values.
    schema_name
        The component schema the enum is, when it is a whole one.

    Returns
    -------
    bool
        Whether every value is lower snake_case or covered by the upper-case exception.
    """
    strings = {v for v in values if isinstance(v, str)}
    if schema_name in UPPER_ENUMS:
        return True
    if strings and any(strings <= family for family in UPPER_FAMILIES):
        return True
    return all(_SNAKE.match(v) or v in KEPT_VALUES for v in strings)


def _enums(node: object, place: str) -> Iterator[tuple[str, Sequence[object]]]:
    """Walk a schema for every enum, with the place it is at.

    Parameters
    ----------
    node
        The schema.
    place
        Its place so far, such as ``schema Thing``.

    Yields
    ------
    tuple[str, Sequence]
        The place (properties joined with dots) and the enum's values.
    """
    if isinstance(node, Mapping):
        if isinstance(node.get("enum"), list):
            yield place, node["enum"]
        for key, child in node.items():
            if key == "properties" and isinstance(child, Mapping):
                for name, prop in child.items():
                    yield from _enums(prop, f"{place}.{name}")
            elif key != "enum":
                yield from _enums(child, place)
    elif isinstance(node, list):
        for child in node:
            yield from _enums(child, place)


def _operations(document: Json) -> Iterator[tuple[str, Json]]:
    """List the platform API's live operations.

    Parameters
    ----------
    document
        The OpenAPI document.

    Yields
    ------
    tuple[str, Mapping]
        ``METHOD /path`` and the operation; the Iceberg REST routes (outside ``/api/``) and
        deprecated operations are left out.
    """
    for path, operations in document.get("paths", {}).items():
        if not path.startswith("/api/"):
            continue
        for method in _METHODS:
            operation = operations.get(method)
            if operation is not None and not operation.get("deprecated"):
                yield f"{method.upper()} {path}", operation


def rest_violations(document: Json) -> Iterator[Violation]:
    """Find the places the REST API breaks a house rule.

    Parameters
    ----------
    document
        The OpenAPI document.

    Yields
    ------
    Violation
        Each one, maybe more than once.
    """
    for name, schema in document.get("components", {}).get("schemas", {}).items():
        for place, values in _enums(schema, f"schema {name}"):
            if not _enum_allowed(values, name if place == f"schema {name}" else None):
                yield Violation("rest-enum-case", place)
    for route, operation in _operations(document):
        yield from _list_violations(document, operation, route)
        if _mentions_next_cursor_header(operation):
            yield Violation("rest-next-cursor-header", route)
        yield from _closed_query_violations(document, operation, route)
        yield from _error_violations(document, operation, route)
        if route.startswith("DELETE "):
            statuses = sorted(s for s in operation.get("responses", {}) if s.startswith("2"))
            if statuses != ["204"]:
                yield Violation("rest-delete-204", route)
        for parameter in operation.get("parameters", []):
            for _place, values in _enums(parameter.get("schema", {}), ""):
                if not _enum_allowed(values, None):
                    yield Violation("rest-enum-case", f"{route} ?{parameter.get('name')}")
        for _place, values in _enums(operation.get("requestBody", {}), ""):
            if not _enum_allowed(values, None):
                yield Violation("rest-enum-case", f"{route} body")


def sdk_violations(snapshot: Json) -> Iterator[Violation]:
    """Find the places the SDK's client breaks a house rule.

    Only the live methods reached through ``lakana.Client`` are checked: the rules are about
    the resource methods (decisions D10 and D11), not the functions of the documented modules.

    Parameters
    ----------
    snapshot
        The SDK's contract snapshot.

    Yields
    ------
    Violation
        Each one.
    """
    for key, item in snapshot.get("items", {}).items():
        if not key.startswith("lakana.Client.") or item.get("kind") != "method":
            continue
        if item.get("deprecated"):
            continue
        name = key.rsplit(".", 1)[-1]
        words = name.split("_")
        if words[0] in {"list", "iter"} and len(words) > 1 and {"page", "all"} & set(words[1:]):
            yield Violation("sdk-paging-name", key)
        parameters = [p for p in item.get("parameters", []) if p.get("kind") not in _VARIADIC]
        for index, parameter in enumerate(parameters):
            if parameter["name"] == "environment":
                if index != 0 or parameter.get("kind") not in _POSITIONAL:
                    yield Violation("sdk-environment-first", key)
            elif not parameter.get("required") and parameter.get("kind") in _POSITIONAL:
                yield Violation("sdk-optional-keyword-only", f"{key}({parameter['name']})")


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
            if verb not in VERBS | DOMAIN_VERBS and not verb.startswith("set-"):
                yield Violation("cli-verb", path)
        for option in item.get("options", []):
            if option.get("deprecated"):
                continue
            for spelling in option.get("spellings", []):
                if _SHORT_FLAG.match(spelling):
                    yield Violation("cli-short-flag", f"{path} {spelling}")
                elif spelling in OTHER_SPELLINGS:
                    yield Violation("cli-flag-spelling", f"{path} {spelling}")


def violations_in(openapi: Json, sdk: Json, cli: Json) -> set[Violation]:
    """Find every violation of the three documents.

    Parameters
    ----------
    openapi
        The OpenAPI document.
    sdk
        The SDK's contract snapshot.
    cli
        The CLI's contract snapshot.

    Returns
    -------
    set[Violation]
        The violations.
    """
    return {*rest_violations(openapi), *sdk_violations(sdk), *cli_violations(cli)}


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


def read_baseline(path: Path) -> set[Violation]:
    """Read a baseline.

    Parameters
    ----------
    path
        Its file.

    Returns
    -------
    set[Violation]
        Its violations; none when the file does not exist.
    """
    if not path.exists():
        return set()
    grouped = json.loads(path.read_text(encoding="utf-8"))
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


def _load(path: Path) -> Json:
    """Read a JSON file.

    Parameters
    ----------
    path
        The file.

    Returns
    -------
    Mapping
        Its document.
    """
    return json.loads(path.read_text(encoding="utf-8"))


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
    found = violations_in(
        _load(root / OPENAPI), _load(root / SDK_SNAPSHOT), _load(root / CLI_SNAPSHOT)
    )
    baseline_path = root / BASELINE
    baseline = read_baseline(baseline_path)
    if args.update:
        baseline = shrink(found, baseline)
        baseline_path.write_text(render_baseline(baseline), encoding="utf-8")
    base = None
    if args.base is not None and Path(args.base).exists():
        base = read_baseline(Path(args.base))
    problems = check(found, baseline, base)
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"The house rules hold: {len(baseline)} known violation(s) in {BASELINE}, none new.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
