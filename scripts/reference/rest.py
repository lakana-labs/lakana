"""The REST API reference: the OpenAPI document of the platform API and one page per OpenAPI tag."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import APIRouter, FastAPI

from scripts.reference.text import cell, escape_text, paragraphs, render_page, title_from_slug

OPENAPI_PAGE = "reference/openapi.json"
OPENAPI_TITLE = "Lakana platform API"
OPENAPI_VERSION = "unreleased"
"""The snapshot's ``info.version``; the release workflow writes the release's version instead."""
CONTRACT_URL = "https://lakana-labs.github.io/lakana/reference/rest-api/"


def render_openapi(routers: Sequence[APIRouter]) -> str:
    """Render the OpenAPI document of the platform REST API.

    Parameters
    ----------
    routers
        The routers of the platform API, in the order the application includes them.

    Returns
    -------
    str
        The document as indented JSON with a final newline. Its ``info.version`` is
        ``OPENAPI_VERSION``, so the snapshot changes only when the API does.
    """
    from lakana_server.api.routing import describe_openapi

    app = FastAPI(
        title=OPENAPI_TITLE,
        version=OPENAPI_VERSION,
        description=(
            "The platform REST API of Lakana: every route under `/api/`. It is a versioned "
            f"contract: {CONTRACT_URL}. The Iceberg REST catalog under `/v1` is not part of "
            "this document; it follows the Apache Iceberg REST catalog specification."
        ),
    )
    for router in routers:
        app.include_router(router)
    describe_openapi(app, routers)
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"


REST_REGION = "rest-pages"
"""The marked region of ``reference/rest-api.md`` that lists the REST pages."""
REST_INDEX_PAGE = "reference/rest-api.md"
_JSON_TYPES = {
    "string": "text",
    "integer": "whole number",
    "number": "number",
    "boolean": "true or false",
    "null": "null",
}
_ROUTES = {True: "route", False: "routes"}
_TAG_SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")


def schema_type(schema: Mapping[str, Any]) -> str:
    """Name the type of an OpenAPI schema in words.

    Parameters
    ----------
    schema
        A JSON schema from the OpenAPI document.

    Returns
    -------
    str
        For example ```ThingOut```, ``text or null``, ``list of `A``` or ``text (date-time)``;
        ``any`` when the schema says nothing the reader can use.
    """
    if "$ref" in schema:
        return f"`{schema['$ref'].rsplit('/', 1)[-1]}`"
    parts = schema.get("anyOf") or schema.get("oneOf")
    if parts:
        names = list(dict.fromkeys(schema_type(part) for part in parts))
        return " or ".join([n for n in names if n != "null"] + [n for n in names if n == "null"])
    if "enum" in schema:
        return "one of " + ", ".join(f"`{_json_value(v)}`" for v in schema["enum"])
    if "const" in schema:
        return f"`{_json_value(schema['const'])}`"
    kind = schema.get("type")
    if kind == "array":
        return "list of " + schema_type(schema.get("items", {}))
    if kind == "object":
        extra = schema.get("additionalProperties")
        if isinstance(extra, Mapping):
            return "mapping of text to " + schema_type(extra)
        return "mapping of text to any" if extra is True else "object"
    if isinstance(kind, str) and kind in _JSON_TYPES:
        name = _JSON_TYPES[kind]
        return f"{name} ({schema['format']})" if "format" in schema else name
    return "any"


def _json_value(value: object) -> str:
    """Spell a JSON value as a reader types it.

    Parameters
    ----------
    value
        An allowed value from a schema.

    Returns
    -------
    str
        A string as is, anything else as JSON.
    """
    return value if isinstance(value, str) else json.dumps(value)


def tag_slug(tag: str) -> str:
    """Name the page of an OpenAPI tag.

    Parameters
    ----------
    tag
        The tag.

    Returns
    -------
    str
        The tag itself when it is lower-case words joined by hyphens; otherwise the tag in lower
        case with every run of other characters turned into one hyphen.

    Raises
    ------
    ValueError
        When the name would be empty, or ``index``, which would make the page the index of the
        ``reference/rest/`` section instead of a page of its own.
    """
    slug = tag if _TAG_SLUG.fullmatch(tag) else re.sub(r"[^a-z0-9]+", "-", tag.lower()).strip("-")
    if slug in {"", "index"}:
        raise ValueError(
            f"the OpenAPI tag {tag!r} gives the page name {slug!r}, which cannot be a page of "
            "its own; rename the tag"
        )
    return slug


_HTTP_METHODS = frozenset({"get", "put", "post", "delete", "options", "head", "patch", "trace"})
"""The keys of an OpenAPI path item that are operations."""


def _tagged(doc: Mapping[str, Any]) -> dict[str, list[tuple[str, str, Mapping[str, Any]]]]:
    """Group the operations of a document by the page of their tag.

    Parameters
    ----------
    doc
        The OpenAPI document.

    Returns
    -------
    dict
        Each page slug, in the order its tag first appears, with the method, path and operation
        of each of its routes in document order.

    Raises
    ------
    ValueError
        When a route has no tag, or two tags give the same page.
    """
    groups: dict[str, list[tuple[str, str, Mapping[str, Any]]]] = {}
    owners: dict[str, str] = {}
    for path, item in doc["paths"].items():
        for method, operation in item.items():
            if method not in _HTTP_METHODS:  # `parameters`, `summary` and the like
                continue
            tags = operation.get("tags")
            if not tags:
                raise ValueError(f"{method.upper()} {path} has no tag; give its router a tag")
            for tag in tags:
                slug = tag_slug(tag)
                owner = owners.setdefault(slug, tag)
                if owner != tag:
                    raise ValueError(
                        f"the tags {owner!r} and {tag!r} give the same page "
                        f"reference/rest/{slug}.md; rename one of them"
                    )
                groups.setdefault(slug, []).append((method, path, operation))
    return groups


def _object_schema(schema: Mapping[str, Any], doc: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Find the object whose fields a body has.

    Parameters
    ----------
    schema
        The body's schema.
    doc
        The OpenAPI document, for its component schemas.

    Returns
    -------
    Mapping or None
        The object schema of a ``$ref``, of an object written in place, or of the one part of a
        union besides ``null``; ``None`` when the body is not such an object.
    """
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        schema = doc.get("components", {}).get("schemas", {}).get(name, {})
    parts = [p for p in schema.get("anyOf", ()) if p.get("type") != "null"]
    if len(parts) == 1:
        return _object_schema(parts[0], doc)
    return schema if "properties" in schema else None


def _field_table(schema: Mapping[str, Any]) -> list[str]:
    """Render the fields of an object schema, one level deep.

    Parameters
    ----------
    schema
        An object schema with ``properties``.

    Returns
    -------
    list of str
        Markdown table lines and a blank line.
    """
    required = set(schema.get("required", ()))
    lines = ["| Field | Type | Required | Description |", "|---|---|---|---|"]
    for name, prop in schema["properties"].items():
        lines.append(
            f"| `{name}` | {cell(escape_text(schema_type(prop)))}"
            f" | {'yes' if name in required else 'no'}"
            f" | {cell(escape_text(prop.get('description', '')))} |"
        )
    return [*lines, ""]


def _body_text(content: Mapping[str, Any]) -> str:
    """Name what an answer's body holds.

    Parameters
    ----------
    content
        The answer's ``content`` by media type.

    Returns
    -------
    str
        The JSON body's type, other media types in code formatting, or ``none``.
    """
    kinds = [
        schema_type(body.get("schema", {})) if media == "application/json" else f"`{media}`"
        for media, body in content.items()
    ]
    return " or ".join(kinds) or "none"


def _render_operation(
    method: str,
    path: str,
    operation: Mapping[str, Any],
    doc: Mapping[str, Any],
    credential: Mapping[str, Any] | None = None,
) -> list[str]:
    """Render one route of a tag page.

    Parameters
    ----------
    method
        The HTTP method, in lower case.
    path
        The route's path.
    operation
        Its operation object.
    doc
        The OpenAPI document, for its component schemas.
    credential
        The credential header the page states once (`_page_credential`), left out of the
        parameter table; ``None`` when the page states none.

    Returns
    -------
    list of str
        Markdown lines.
    """
    out = [f"## `{method.upper()} {path}`", ""]
    if operation.get("deprecated"):
        out += [
            "Deprecated: it will be removed in a major release (see "
            "[Deprecations](../rest-api.md#deprecations)).",
            "",
        ]
    for text in (operation.get("summary", ""), operation.get("description", "")):
        if text:
            out += [escape_text(paragraphs(text)), ""]
    params = [p for p in operation.get("parameters", []) if not _same_header(p, credential)]
    if params:
        out += ["Parameters:", "", "| Name | In | Required | Type | Description |"]
        out.append("|---|---|---|---|---|")
        for param in params:
            out.append(
                f"| `{param['name']}` | {param['in']} | {'yes' if param.get('required') else 'no'}"
                f" | {cell(escape_text(schema_type(param.get('schema', {}))))}"
                f" | {cell(escape_text(param.get('description', '')))} |"
            )
        out.append("")
    body = operation.get("requestBody")
    if body:
        media, content = next(iter(body["content"].items()))
        schema = content.get("schema", {})
        need = "required" if body.get("required") else "optional"
        out += [f"Request body ({media}, {need}): {escape_text(schema_type(schema))}", ""]
        fields = _object_schema(schema, doc)
        if fields is not None:
            out += _field_table(fields)
    answers = operation.get("responses", {})
    out += ["Answers:", "", "| Status | Meaning | Body |", "|---|---|---|"]
    for status, answer in answers.items():
        out.append(
            f"| `{status}` | {cell(escape_text(answer.get('description', '')))}"
            f" | {cell(escape_text(_body_text(answer.get('content', {}))))} |"
        )
    return [*out, "", *_answer_fields(answers, doc)]


def _answer_fields(answers: Mapping[str, Any], doc: Mapping[str, Any]) -> list[str]:
    """Render the fields of a route's successful answer.

    Parameters
    ----------
    answers
        The route's answers by status.
    doc
        The OpenAPI document, for its component schemas.

    Returns
    -------
    list of str
        The field table of the first ``2xx`` answer whose JSON body is a ``$ref`` to an object,
        under ``Answer fields:``; empty when there is none.
    """
    for status, answer in answers.items():
        schema = answer.get("content", {}).get("application/json", {}).get("schema", {})
        fields = _object_schema(schema, doc) if "$ref" in schema else None
        if status.startswith("2") and fields is not None:
            return [f"Answer fields: {schema_type(schema)}", "", *_field_table(fields)]
    return []


_CREDENTIAL_HEADER = "authorization"
"""The header that carries the caller's credential; nearly every route takes it."""


def _same_header(param: Mapping[str, Any], credential: Mapping[str, Any] | None) -> bool:
    """Tell whether a parameter is the credential header a page states once.

    Parameters
    ----------
    param
        A parameter of a route.
    credential
        The page's credential header, or ``None``.

    Returns
    -------
    bool
        True when both name the same header with the same description, need and type, so
        a route whose header differs in any of them keeps its own row.
    """
    return credential is not None and all(
        param.get(key) == credential.get(key)
        for key in ("name", "in", "description", "required", "schema")
    )


def _page_credential(
    operations: Sequence[tuple[str, str, Mapping[str, Any]]],
) -> tuple[Mapping[str, Any] | None, list[str], list[str]]:
    """Find the credential header of a page's routes, to state it once instead of per route.

    Parameters
    ----------
    operations
        The method, path and operation of each route of the page.

    Returns
    -------
    tuple
        The first route's ``authorization`` header parameter, or ``None`` when no route takes
        one; then the routes that take that same header and the routes that do not, each as
        ``METHOD /path``.
    """
    headers = [
        p
        for _, _, operation in operations
        for p in operation.get("parameters", [])
        if p.get("in") == "header" and p.get("name") == _CREDENTIAL_HEADER
    ]
    if not headers:
        return None, [], []
    credential = headers[0]
    taking: list[str] = []
    without: list[str] = []
    for method, path, operation in operations:
        takes = any(_same_header(p, credential) for p in operation.get("parameters", []))
        (taking if takes else without).append(f"`{method.upper()} {path}`")
    return credential, taking, without


def _listed(names: Sequence[str]) -> str:
    """Join names as a sentence lists them.

    Parameters
    ----------
    names
        At least one name.

    Returns
    -------
    str
        ``a``, ``a and b`` or ``a, b and c``.
    """
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _credential_text(
    credential: Mapping[str, Any], taking: Sequence[str], without: Sequence[str]
) -> str:
    """Say once which routes of a page take the credential header, and what it holds.

    Parameters
    ----------
    credential
        The header parameter.
    taking
        The routes of the page that take it.
    without
        The routes of the page that do not.

    Returns
    -------
    str
        One paragraph, naming whichever list of routes is shorter.
    """
    if not without:
        routes = "Every route on this page takes"
    elif len(without) <= len(taking):
        routes = f"Every route on this page but {_listed(without)} takes"
    else:
        routes = f"Of the routes on this page, only {_listed(taking)} {_TAKE[len(taking) == 1]}"
    return escape_text(
        f"{routes} the `{credential['name']}` header, which the parameter tables leave out: "
        f"{credential.get('description', '')}"
    )


_TAKE = {True: "takes", False: "take"}


def render_rest_pages(doc: Mapping[str, Any]) -> dict[str, str]:
    """Render one REST API reference page per OpenAPI tag.

    Parameters
    ----------
    doc
        The OpenAPI document of the platform API.

    Returns
    -------
    dict of str to str
        Each page by site-relative path, ``reference/rest/<tag_slug(tag)>.md``, in the order the
        tags first appear over the document's paths.
    """
    pages: dict[str, str] = {}
    for slug, operations in _tagged(doc).items():
        lines = [
            f"# REST API: {title_from_slug(slug)}",
            "",
            "These routes of the platform API come from its [OpenAPI document](../openapi.json);"
            " [The REST API as a contract](../rest-api.md) says what Lakana promises about them.",
            "",
        ]
        credential, taking, without = _page_credential(operations)
        if credential is not None:
            lines += [_credential_text(credential, taking, without), ""]
        for method, path, operation in operations:
            lines += _render_operation(method, path, operation, doc, credential)
        pages[f"reference/rest/{slug}.md"] = render_page(lines, "openapi.json")
    return pages


def rest_index(doc: Mapping[str, Any]) -> str:
    """Render the list of REST pages for the index page's ``rest-pages`` region.

    Parameters
    ----------
    doc
        The OpenAPI document of the platform API.

    Returns
    -------
    str
        One Markdown list line per tag page with its number of routes.
    """
    return "".join(
        f"- [{title_from_slug(slug)}](rest/{slug}.md): {len(ops)} {_ROUTES[len(ops) == 1]}\n"
        for slug, ops in _tagged(doc).items()
    )
