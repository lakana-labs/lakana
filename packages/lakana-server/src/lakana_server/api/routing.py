"""The route class every JSON route of the server uses: authenticate before the body is read."""

from __future__ import annotations

import functools
import inspect
import re
from collections.abc import Callable, Coroutine, Iterable
from http import HTTPStatus
from typing import Any, get_args

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.types import Scope

from lakana_server.api.responses import document_every_route
from lakana_server.browser_session import require_interface
from lakana_server.deps import authenticate_before_body, get_principal
from lakana_server.errors import app_path


def depends_on_get_principal(dependant: Dependant) -> bool:
    """Say whether a route authenticates through `get_principal`, at any depth.

    Parameters
    ----------
    dependant
        The route's dependency tree.

    Returns
    -------
    bool
        Whether `get_principal` is in it.
    """
    return any(
        child.call is get_principal or depends_on_get_principal(child)
        for child in dependant.dependencies
    )


def credential_check(routers: Iterable[APIRouter], *, interface: bool) -> Callable[[Scope], bool]:
    """Build the question whether a request's credential will be verified, from the routes.

    Only a route that calls `get_principal` counts, so a new open route needs no entry anywhere.

    Parameters
    ----------
    routers
        The routers the application includes, none of them with a prefix added at inclusion.
    interface
        Whether the web interface is on. While it is off, its routes (`require_interface`) refuse
        every request whatever its credential, so none of them counts.

    Returns
    -------
    Callable
        Takes a request's scope; `True` if the route that serves it calls `get_principal`.
    """
    by_method: dict[str, list[tuple[re.Pattern[str], bool]]] = {}
    for route in (route for router in routers for route in router.routes):
        if isinstance(route, APIRoute):
            refuses = not interface and any(
                child.call is require_interface for child in route.dependant.dependencies
            )
            checks = not refuses and depends_on_get_principal(route.dependant)
            for method in route.methods or ():
                by_method.setdefault(method, []).append((route.path_regex, checks))

    def checks_credential(scope: Scope) -> bool:
        """Say whether the first route that matches, which is the one that runs, checks it.

        Parameters
        ----------
        scope
            The scope of an HTTP request.

        Returns
        -------
        bool
            `False` also without a route.
        """
        path = app_path(scope)
        routes = by_method.get(scope["method"], [])
        return next((checks for regex, checks in routes if regex.match(path)), False)

    return checks_credential


_SECTION = re.compile(
    r"^(?:Parameters|Other Parameters|Returns|Yields|Receives|Raises|Warns|Warnings|See Also"
    r"|Notes|References|Examples)\n-+$",
    re.MULTILINE,
)
"""A numpydoc section heading: a known section name over a line of dashes."""


def split_public_text(doc: str | None) -> tuple[str | None, str | None]:
    """Split a route's docstring into the summary and description its API users read.

    The text before the first numpydoc section (``Parameters``, ``Returns``, ``Raises``, ...)
    is written for the people who call the route; the sections are for the people who
    maintain it and stay out of the OpenAPI document.

    Parameters
    ----------
    doc
        The docstring of a route's function, or ``None``.

    Returns
    -------
    tuple of (str or None, str or None)
        The first line without its closing full stop, and the rest of the public text, each
        ``None`` when there is none.
    """
    if doc is None or not doc.strip():
        return None, None
    heading = _SECTION.search(doc)
    public = (doc[: heading.start()] if heading else doc).strip()
    summary, _, description = public.partition("\n")
    description = re.sub(r"(?<!\n)\n(?!\n)", " ", description.strip())
    return summary.strip().rstrip("."), description or None


def section_docs(doc: str | None, section: str) -> dict[str, str]:
    """Read the entries of one numpydoc section of a docstring.

    Parameters
    ----------
    doc
        A docstring, or ``None``.
    section
        The section's heading, such as ``Parameters`` or ``Returns``.

    Returns
    -------
    dict of str to str
        The text of each entry, its lines joined by a space, by the entry's name (for
        ``Returns``, its type).
    """
    if doc is None:
        return {}
    found: dict[str, str] = {}
    in_section = False
    name = None
    lines = doc.split("\n")
    for index, line in enumerate(lines):
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if _SECTION.match(f"{line}\n{following}"):
            in_section = line.strip() == section
            name = None
        elif in_section and line.strip() and set(line.strip()) != {"-"}:
            if line.startswith((" ", "\t")):
                if name is not None:
                    found[name] = f"{found[name]} {line.strip()}".strip()
            else:
                name = line.split(":")[0].strip()
                found[name] = ""
    return found


def parameter_docs(doc: str | None) -> dict[str, str]:
    """Read the ``Parameters`` section of a docstring.

    Parameters
    ----------
    doc
        The docstring of a route's function, or ``None``.

    Returns
    -------
    dict of str to str
        The text of each documented parameter, its lines joined by a space, by name.
    """
    return section_docs(doc, "Parameters")


def _route_parameter_docs(dependant: Dependant) -> dict[str, str]:
    """Read the ``Parameters`` of a route's function and of every function it depends on.

    So parameters that several routes share (the filters of a list, its paging) are declared and
    documented once, in the dependency that reads them. A route's own entry wins.

    Parameters
    ----------
    dependant
        The route's function, or one it depends on.

    Returns
    -------
    dict of str to str
        Each parameter's text by its name.
    """
    texts: dict[str, str] = {}
    for dependency in dependant.dependencies:
        texts |= _route_parameter_docs(dependency)
    return texts | parameter_docs(inspect.getdoc(dependant.call))


def public_text(doc: str) -> str:
    """Keep the part of a docstring before its first numpydoc section.

    Parameters
    ----------
    doc
        A docstring.

    Returns
    -------
    str
        The text, its paragraphs separated by a blank line and the lines of each joined; empty
        when the docstring starts with a section.
    """
    heading = _SECTION.search(doc)
    public = (doc[: heading.start()] if heading else doc).strip()
    return re.sub(r"(?<!\n)\n(?!\n)", " ", public)


VALIDATION_MEANING = (
    "The parameters or the body do not match what the route takes; `detail` says what is "
    "wrong and `problems` lists each problem with its field."
)
"""What a 422 answer means, instead of FastAPI's "Validation Error"."""

_FASTAPI_SUCCESS = "Successful Response"
_FASTAPI_VALIDATION = "Validation Error"


def _field_docs(model: type[BaseModel]) -> dict[str, str]:
    """Read the text of a model's fields from its docstring and those of its bases.

    Parameters
    ----------
    model
        A pydantic model.

    Returns
    -------
    dict of str to str
        Each field's entry of a ``Parameters`` section; a subclass's entry wins over its base's.
    """
    found: dict[str, str] = {}
    for cls in reversed(model.__mro__):
        found.update({k: v for k, v in parameter_docs(inspect.getdoc(cls)).items() if v})
    return found


def _models(routes: Iterable[APIRoute]) -> dict[str, type[BaseModel]]:
    """Find the models of the routes' bodies and answers, and the models in their fields.

    Parameters
    ----------
    routes
        The routes.

    Returns
    -------
    dict
        Each model by its class name, the name its component schema has; a name two models
        share is left out, since the document cannot say which is meant.
    """
    found: dict[str, set[type[BaseModel]]] = {}

    def walk(annotation: object) -> None:
        """Note the models an annotation names, and the models of their fields.

        Parameters
        ----------
        annotation
            A type, a generic alias or anything else.
        """
        for arg in get_args(annotation):
            walk(arg)
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            models = found.setdefault(annotation.__name__, set())
            if annotation not in models:
                models.add(annotation)
                for field in annotation.model_fields.values():
                    walk(field.annotation)

    for route in routes:
        walk(route.response_model)
        for answer in route.responses.values():
            walk(answer.get("model"))
        for param in route.dependant.body_params:
            walk(param.field_info.annotation)
    return {name: next(iter(models)) for name, models in found.items() if len(models) == 1}


def _describe_schema(schema: dict[str, Any], model: type[BaseModel] | None) -> None:
    """Describe a model's fields from its docstring, and keep only its public text.

    Pydantic makes a model's whole docstring its description. The ``Parameters`` section
    describes the fields, so each field without a description of its own takes its entry (for
    a field it inherits, the base's); the model's description becomes its public text, and the
    other sections, written for the people who maintain the model, stay out. Running it twice
    changes nothing.

    Parameters
    ----------
    schema
        A component schema of the document, changed in place.
    model
        The model it was made from, or ``None`` when that is not known: then only the schema's
        own description is read.
    """
    doc = schema.get("description")
    fields = _field_docs(model) if model is not None else parameter_docs(doc)
    aliases = {
        alias: name
        for name, field in (model.model_fields.items() if model is not None else ())
        for alias in (field.alias, field.serialization_alias)
        if alias
    }
    for name, prop in schema.get("properties", {}).items():
        text = fields.get(name) or fields.get(aliases.get(name, name))
        if not prop.get("description") and text:
            prop["description"] = text
    if not isinstance(doc, str):
        return
    public = public_text(doc)
    if public:
        schema["description"] = public
    else:
        del schema["description"]


def _inline_schemas(operation: dict[str, Any]) -> list[dict[str, Any]]:
    """Find the object schemas a route's bodies write in place rather than in the components.

    A route that reads its body by hand gives its schema in ``openapi_extra`` (the CI-token
    exchange does), so the schema and the ones nested in it are in the operation itself.

    Parameters
    ----------
    operation
        An operation of the document.

    Returns
    -------
    list of dict
        Every schema with ``properties`` in the request body and the answers, outermost first.
    """
    found: list[dict[str, Any]] = []

    def walk(node: object) -> None:
        """Collect the object schemas in a part of the operation.

        Parameters
        ----------
        node
            Any JSON value.
        """
        if isinstance(node, dict):
            if node.get("type") == "object" and isinstance(node.get("properties"), dict):
                found.append(node)  # an object schema, not a field named `properties`
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(operation.get("requestBody"))
    walk(operation.get("responses"))
    return found


def _describe_answers(operation: dict[str, Any], returns: str | None) -> None:
    """Replace FastAPI's default text of a route's answers with what they mean.

    Parameters
    ----------
    operation
        An operation of the document, changed in place.
    returns
        The text of the ``Returns`` section of the route's docstring, or ``None``. A text that
        starts with the status, as a route without a body says it (``204, clearing the session
        cookie.``), gives the status's name and the rest.
    """
    for status, answer in operation.get("responses", {}).items():
        text = answer.get("description")
        if text == _FASTAPI_SUCCESS and status.isdigit():
            phrase = HTTPStatus(int(status)).phrase
            said = returns or ""
            if said.startswith(status):  # "204." or "204, clearing the session cookie."
                rest = said.removeprefix(status).lstrip(" .,;")
                said = f"{phrase}: {rest}" if rest else ""
            answer["description"] = said or f"{phrase}."
        elif text == _FASTAPI_VALIDATION:
            answer["description"] = VALIDATION_MEANING


def describe_openapi(app: FastAPI, routers: Iterable[APIRouter]) -> None:
    """Add the documented text of the parameters, answers and models to an app's OpenAPI document.

    The text is written into the finished document, not into the functions' signatures,
    because FastAPI builds a route's parameters from the signature in ways that change between
    versions. A description set in the code (``Query(description=...)``, ``Field(description=
    ...)``, a ``responses`` entry) is kept. A path or query parameter takes its entry of the
    ``Parameters`` section of the route or of the dependency that reads it; a successful answer
    the ``Returns`` text (else its status's name) instead of "Successful Response"; a 422
    `VALIDATION_MEANING` instead of "Validation Error"; a model's field its entry of the model's
    ``Parameters`` section, and the model only
    its public text (`public_text`), in the components and in a body written in place. Every
    route documents a 429 with `Retry-After` (`document_every_route`).

    Parameters
    ----------
    app
        The application whose ``openapi`` method is wrapped.
    routers
        The routers whose routes the document describes; their functions' ``Parameters``
        sections (`parameter_docs`) are the source.
    """
    routers = tuple(routers)
    original = app.openapi

    @functools.cache
    def documented() -> tuple[
        dict[tuple[str, str], dict[str, str]],
        dict[tuple[str, str], str | None],
        dict[str, type[BaseModel]],
    ]:
        """Read the routes' and models' documented text, once, when the document is first built.

        Reading it costs about 10 ms, which an app that never builds its document (a test,
        a server nobody asks for `/openapi.json`) does not pay.

        Returns
        -------
        tuple
            The ``Parameters`` entries and the ``Returns`` text of each operation, by
            ``(path, method)``, and each model by its class name (`_models`).
        """
        endpoints = {
            (route.path, method.lower()): inspect.getdoc(route.endpoint)
            for router in routers
            for route in router.routes
            if isinstance(route, APIRoute)
            for method in route.methods or ()
        }
        docs = {
            (route.path, method.lower()): _route_parameter_docs(route.dependant)
            for router in routers
            for route in router.routes
            if isinstance(route, APIRoute)
            for method in route.methods or ()
        }
        returns = {
            key: " ".join(text for text in section_docs(doc, "Returns").values() if text) or None
            for key, doc in endpoints.items()
        }
        models = _models(
            route for router in routers for route in router.routes if isinstance(route, APIRoute)
        )
        return docs, returns, models

    def openapi() -> dict[str, Any]:
        """Build the document, then describe the parameters that have no text yet.

        Returns
        -------
        dict
            The OpenAPI document.
        """
        docs, returns, models = documented()
        document = original()
        for path, item in document["paths"].items():
            for method, operation in item.items():
                texts = docs.get((path, method), {})
                for parameter in operation.get("parameters", []):
                    if not parameter.get("description") and parameter["name"] in texts:
                        parameter["description"] = texts[parameter["name"]]
                _describe_answers(operation, returns.get((path, method)))
                for schema in _inline_schemas(operation):
                    _describe_schema(schema, models.get(schema.get("title", "")))
        for name, schema in document.get("components", {}).get("schemas", {}).items():
            _describe_schema(schema, models.get(name))
        document_every_route(document)
        return document

    app.openapi = openapi


class AuthenticateFirstRoute(APIRoute):
    """An `APIRoute` that verifies the caller before FastAPI reads a JSON body.

    FastAPI reads and decodes a request body before it resolves any dependency, so an
    unauthenticated caller could make the server decode a body (and get a 422 where a 401 is
    right). A route with no body model, or one that does not authenticate with `get_principal`, is
    unchanged.

    The route's summary and description in the OpenAPI document come from the public part of
    its docstring (`split_public_text`) unless the decorator sets them; the description of each
    path and query parameter comes from the docstring's ``Parameters`` section
    (`describe_openapi`), so the docstring stays the one place a route is described.
    """

    # APIRoute's own keyword arguments, passed on whole, so there is no narrower type.
    def __init__(self, path: str, endpoint: Callable[..., Any], **kwargs: Any) -> None:  # ruff: ignore[any-type]
        """Build the route, taking its summary and description from the docstring.

        Parameters
        ----------
        path
            The route's path.
        endpoint
            The function that serves it.
        **kwargs
            Every other `APIRoute` argument. A ``summary`` or ``description`` given here is kept.
        """
        summary, description = split_public_text(inspect.getdoc(endpoint))
        if kwargs.get("summary") is None:
            kwargs["summary"] = summary
        if not kwargs.get("description"):
            # Never None or empty: FastAPI would fall back to the whole docstring.
            kwargs["description"] = description or (f"{summary}." if summary else None)
        super().__init__(path, endpoint, **kwargs)

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        """Wrap the handler of a route with a body model in an authentication step.

        Returns
        -------
        Callable
            The original handler, or one that calls `authenticate_before_body` first when the
            route has a JSON body and authenticates with `get_principal`. An authentication
            failure is raised from inside the handler, so a subclass that shapes errors (the
            Iceberg route) shapes this one too.
        """
        original = super().get_route_handler()
        if self.body_field is None or not depends_on_get_principal(self.dependant):
            return original

        async def authenticated_first(request: Request) -> Response:
            """Authenticate, then run the original handler.

            Parameters
            ----------
            request
                The incoming request.

            Returns
            -------
            Response
                The original handler's response.
            """
            await run_in_threadpool(authenticate_before_body, request)
            return await original(request)

        return authenticated_first
