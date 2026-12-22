"""Tests for the user-facing description of a route and for the documented error answers."""

import importlib
import inspect
import pkgutil
from typing import Annotated

import pytest
from fastapi import APIRouter, FastAPI, Path, Query, params
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

from lakana_server.api import routing
from lakana_server.api.responses import ERROR_MEANING, RETRY_AFTER_HEADER, ErrorOut, errors
from lakana_server.api.routing import (
    VALIDATION_MEANING,
    AuthenticateFirstRoute,
    describe_openapi,
    parameter_docs,
    split_public_text,
)


def test_the_public_text_ends_at_the_first_numpydoc_section() -> None:
    """Everything before ``Parameters`` is the public text; the first line is the summary."""
    doc = (
        "Do the thing.\n\nIt does it well.\n\nIt is quick.\n\n"
        "Parameters\n----------\nx\n    The x.\n\nRaises\n------\nFoo\n    Never.\n"
    )
    assert split_public_text(doc) == ("Do the thing", "It does it well.\n\nIt is quick.")


@pytest.mark.parametrize("heading", ["Returns", "Raises", "Notes", "See Also", "Examples"])
def test_any_numpydoc_section_ends_the_public_text(heading: str) -> None:
    """A docstring without ``Parameters`` is cut at whichever section comes first."""
    doc = f"Do it.\n\nMore.\n\n{heading}\n{'-' * len(heading)}\nstuff\n"
    assert split_public_text(doc) == ("Do it", "More.")


def test_a_docstring_with_one_line_has_no_description() -> None:
    """A summary alone leaves the description empty."""
    assert split_public_text("Do it.\n\nParameters\n----------\nx\n    The x.\n") == (
        "Do it",
        None,
    )


def test_a_dash_line_in_prose_is_not_a_section() -> None:
    """A heading needs a line of dashes right under a known section name."""
    assert split_public_text("Do it.\n\nWord\n----\nmore text\n") == (
        "Do it",
        "Word ---- more text",
    )


def test_no_docstring_gives_nothing() -> None:
    """A function without a docstring gets FastAPI's default summary."""
    assert split_public_text(None) == (None, None)
    assert split_public_text("   ") == (None, None)


def _app_with(router: APIRouter) -> dict:
    """Serve one router and return the OpenAPI document.

    Parameters
    ----------
    router
        The router to include.

    Returns
    -------
    dict
        The OpenAPI document.
    """
    app = FastAPI()
    app.include_router(router)
    describe_openapi(app, [router])
    return app.openapi()


def test_a_route_takes_summary_and_description_from_its_docstring() -> None:
    """The document shows the public text and none of the maintainer text."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x")
    def route() -> None:
        """Show the thing.

        Anyone may ask.

        Raises
        ------
        lakana_core.errors.NotFoundError
            Mapped to 404.
        """

    operation = _app_with(router)["paths"]["/x"]["get"]
    assert operation["summary"] == "Show the thing"
    assert operation["description"] == "Anyone may ask."


def test_an_explicit_summary_and_description_win() -> None:
    """What the decorator says is not replaced by the docstring."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x", summary="Mine", description="Mine too.")
    def route() -> None:
        """Show the thing.

        Anyone may ask.
        """

    operation = _app_with(router)["paths"]["/x"]["get"]
    assert (operation["summary"], operation["description"]) == ("Mine", "Mine too.")


def test_errors_document_each_status_once_with_the_error_body() -> None:
    """Each code has a description and the ``detail``/``type`` (``reason``) body of the API."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x", responses=errors(404, 409))
    def route() -> None:
        """Show the thing."""

    responses = _app_with(router)["paths"]["/x"]["get"]["responses"]
    assert set(responses) == {"200", "404", "409"}
    assert responses["404"]["description"] == ERROR_MEANING[404]
    schema = responses["409"]["content"]["application/json"]["schema"]
    assert schema == {"$ref": "#/components/schemas/ErrorOut"}
    assert set(ErrorOut.model_fields) == {"detail", "type", "code", "reason", "state", "field"}


def test_every_platform_route_documents_429_with_retry_after() -> None:
    """A route under /api/ documents 429 and `Retry-After` unasked; the Iceberg catalog does not."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/api/v1/x", responses=errors(404))
    def route() -> None:
        """Show the thing."""

    @router.get("/v1/config")
    def iceberg() -> None:
        """Show the catalog's configuration."""

    paths = _app_with(router)["paths"]
    assert paths["/api/v1/x"]["get"]["responses"]["429"] == {
        "description": ERROR_MEANING[429],
        "headers": {"Retry-After": RETRY_AFTER_HEADER},
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorOut"}}},
    }
    assert "429" not in paths["/v1/config"]["get"]["responses"]


def test_an_unknown_status_is_refused() -> None:
    """A code with no shared meaning is a mistake in the route, found at import."""
    with pytest.raises(KeyError):
        errors(418)


def test_parameter_docs_read_the_parameters_section() -> None:
    """Each parameter's text is its indented lines joined, with or without a type."""
    doc = (
        "Do it.\n\nParameters\n----------\nenv\n    Environment name.\n"
        "limit : int\n    How many,\n    at most.\n\nReturns\n-------\nint\n    A number.\n"
    )
    assert parameter_docs(doc) == {"env": "Environment name.", "limit": "How many, at most."}
    assert parameter_docs(None) == {}
    assert parameter_docs("Do it.") == {}


def test_an_indented_line_before_any_parameter_name_is_ignored() -> None:
    """A continuation line with no parameter above it belongs to none."""
    doc = "Do it.\n\nParameters\n----------\n    stray text\nenv\n    Environment name.\n"
    assert parameter_docs(doc) == {"env": "Environment name."}


def test_a_request_parameter_takes_its_description_from_the_docstring() -> None:
    """Path and query parameters show the text of the ``Parameters`` section; a set one wins."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x/{name}")
    def route(name: str, days: int = 7, own: str = Query(default="", description="Mine.")) -> None:
        """Show the thing.

        Parameters
        ----------
        name
            The thing's name.
        days
            How far back to look.
        own
            Not used.
        """

    parameters = _app_with(router)["paths"]["/x/{name}"]["get"]["parameters"]
    assert {p["name"]: p["description"] for p in parameters} == {
        "name": "The thing's name.",
        "days": "How far back to look.",
        "own": "Mine.",
    }


def test_a_route_with_a_one_line_text_publishes_that_line_only() -> None:
    """Without a description FastAPI would fall back to the whole docstring; here it does not."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x")
    def route() -> None:
        """Show the thing.

        Raises
        ------
        lakana_core.errors.NotFoundError
            Mapped to 404.
        """

    operation = _app_with(router)["paths"]["/x"]["get"]
    assert operation["summary"] == "Show the thing"
    assert operation["description"] == "Show the thing."


def test_describing_a_parameter_keeps_the_constraints_declared_in_annotated() -> None:
    """A length or range set inside ``Annotated`` still rejects a value that breaks it."""
    router = APIRouter(route_class=AuthenticateFirstRoute)
    job = Annotated[str, Path(min_length=1, max_length=5)]
    count = Annotated[int, Query(ge=1, le=10)]

    @router.get("/x/{name}")
    def route(name: job, n: count = 3) -> None:
        """Show the thing.

        Parameters
        ----------
        name
            The thing's name.
        n
            How many.
        """

    app = FastAPI()
    app.include_router(router)
    describe_openapi(app, [router])
    client = TestClient(app)
    assert client.get("/x/abcde").status_code == 200
    assert client.get("/x/abcdef").status_code == 422
    assert client.get("/x/abc?n=11").status_code == 422
    assert client.get("/x/abc?n=0").status_code == 422
    described = {
        p["name"]: p["description"]
        for p in app.openapi()["paths"]["/x/{name}"]["get"]["parameters"]
    }
    assert described == {"name": "The thing's name.", "n": "How many."}


def _platform_endpoints() -> list:
    """List the function of every route of the platform routers.

    Returns
    -------
    list
        The endpoints.
    """
    from lakana_server.app import ROUTERS

    return [r.endpoint for router in ROUTERS for r in router.routes if isinstance(r, APIRoute)]


def test_every_platform_function_with_a_dependency_is_a_route() -> None:
    """A route function that lost its decorator would silently leave the API."""
    import lakana_server.api.platform as package

    routes = set(_platform_endpoints())
    orphans = []
    for info in pkgutil.iter_modules(package.__path__):
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        for name, function in inspect.getmembers(module, inspect.isfunction):
            if function.__module__ != module.__name__:
                continue
            depends = [
                p
                for p in inspect.signature(function).parameters.values()
                if isinstance(p.default, params.Depends)
            ]
            if depends and function not in routes:
                orphans.append(f"{info.name}.{name}")
    assert orphans == []


def test_every_route_resolves_its_dependencies() -> None:
    """FastAPI analyses a route's parameters lazily; a mistake in one must fail here, not live."""
    from fastapi.dependencies.utils import get_dependant

    from lakana_server.app import ROUTERS

    for router in ROUTERS:
        for route in router.routes:
            if isinstance(route, APIRoute):
                assert get_dependant(path=route.path, call=route.endpoint) is not None


def test_a_request_with_a_default_parameter_is_served() -> None:
    """A described query parameter keeps its default and its type, on any FastAPI."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x")
    def route(deleted: bool = False) -> bool:
        """Show the thing.

        Parameters
        ----------
        deleted
            Whether to show the deleted ones.

        Returns
        -------
        bool
            The flag.
        """
        return deleted

    app = FastAPI()
    app.include_router(router)
    describe_openapi(app, [router])
    client = TestClient(app)
    assert client.get("/x").json() is False
    assert client.get("/x?deleted=true").json() is True
    assert app.openapi() is app.openapi()


def test_the_shared_403_meaning_claims_nothing_some_routes_do_not_do() -> None:
    """Token refusals on Home's routes and picture reads are not audited, so no audit claim."""
    assert "audit" not in ERROR_MEANING[403]
    assert ERROR_MEANING[403].startswith("Signed in, but not allowed to do this")


def test_only_a_route_that_sets_the_next_cursor_header_documents_it() -> None:
    """A route that names `X-Next-Cursor` in its docs must set the header (#492).

    `GET /api/v1/audit-events` said its cursor was in the header while it sends it only in the
    body as `next_cursor`, and the REST reference repeated the claim.
    """
    from lakana_server.app import ROUTERS

    wrong = [
        f"{method} {route.path}"
        for router in ROUTERS
        for route in router.routes
        if isinstance(route, APIRoute)
        and "X-Next-Cursor" in (inspect.getdoc(route.endpoint) or "")
        and "set_next_cursor(" not in inspect.getsource(route.endpoint)
        for method in sorted(route.methods or ())
    ]
    assert wrong == []


class ThingIn(BaseModel):
    """Request body for a thing.

    Sent by the web interface and the CLI.

    Parameters
    ----------
    name
        The thing's name,
        unique.
    size
        Not used: the field says it itself.

    Notes
    -----
    Built by the service; a maintainer's note.
    """

    name: str
    size: int = Field(default=1, description="How big.")
    colour: str = ""


def test_a_model_s_fields_take_their_text_from_its_parameters_section() -> None:
    """Field descriptions were empty on every REST page (#654); the docstring has them.

    The model's description is its public part, the text before the first section; a
    description set on the field wins, and the other sections stay out.
    """
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.post("/x", status_code=204)
    def route(body: ThingIn) -> None:
        """Make a thing."""

    schema = _app_with(router)["components"]["schemas"]["ThingIn"]
    assert (
        schema["description"]
        == "Request body for a thing.\n\nSent by the web interface and the CLI."
    )
    properties = schema["properties"]
    assert properties["name"]["description"] == "The thing's name, unique."
    assert properties["size"]["description"] == "How big."
    assert "description" not in properties["colour"]


def test_a_model_with_sections_only_has_no_description() -> None:
    """An empty public part leaves no description rather than the maintainer's sections."""

    class Bare(BaseModel):
        x: int

    Bare.__doc__ = "Parameters\n----------\nx\n    The x.\n"
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x", response_model=Bare)
    def route() -> None:
        """Show the thing."""

    schema = _app_with(router)["components"]["schemas"]["Bare"]
    assert "description" not in schema
    assert schema["properties"]["x"]["description"] == "The x."


def test_a_successful_answer_says_what_the_route_returns() -> None:
    """FastAPI's "Successful Response" said nothing; the docstring's ``Returns`` text does."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x")
    def show() -> int:
        """Show the thing.

        Returns
        -------
        int
            The thing's number,
            counted from one.
        """
        return 1

    @router.post("/x", status_code=201, response_model=int)
    def make() -> None:
        """Make a thing."""

    @router.delete("/x", status_code=204)
    def drop() -> None:
        """Drop the thing."""

    @router.patch("/x", status_code=204)
    def end() -> None:
        """End the thing.

        Returns
        -------
        None
            204, clearing the cookie.
        """

    @router.post("/y", status_code=204)
    def bare() -> None:
        """Bare.

        Returns
        -------
        None
            204.
        """

    @router.put("/x", responses={200: {"description": "Mine."}})
    def put() -> int:
        """Put the thing.

        Returns
        -------
        int
            Not used.
        """
        return 1

    paths = _app_with(router)["paths"]["/x"]
    assert (
        paths["get"]["responses"]["200"]["description"] == "The thing's number, counted from one."
    )
    assert paths["post"]["responses"]["201"]["description"] == "Created."
    assert paths["delete"]["responses"]["204"]["description"] == "No Content."
    assert paths["put"]["responses"]["200"]["description"] == "Mine."
    assert paths["patch"]["responses"]["204"]["description"] == "No Content: clearing the cookie."
    y = _app_with(router)["paths"]["/y"]["post"]["responses"]["204"]
    assert y["description"] == "No Content."


def test_a_validation_error_says_what_it_means() -> None:
    """FastAPI's "Validation Error" named the class; the answer says what to look at."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x")
    def route(limit: int = 3) -> None:
        """Show the thing.

        Parameters
        ----------
        limit
            How many.
        """

    document = _app_with(router)
    answer = document["paths"]["/x"]["get"]["responses"]["422"]
    assert answer["description"] == VALIDATION_MEANING
    body = document["components"]["schemas"]["HTTPValidationError"]
    assert body["properties"]["code"]["type"] == "string"
    assert "code" in body["required"]
    assert "invalid_request" in body["properties"]["code"]["description"]


class BigThingOut(ThingIn):
    """A thing with more.

    Parameters
    ----------
    extra
        The more.
    """

    extra: str = ""


class Holder(BaseModel):
    """Holds things.

    Parameters
    ----------
    things
        The things.
    answer
        Sent as ``reply``.
    shown
        Answered as ``seen``.
    """

    things: list[BigThingOut] = Field(default_factory=list)
    answer: str = Field(default="", alias="reply")
    shown: str = Field(default="", serialization_alias="seen")


def test_a_field_a_model_inherits_takes_the_text_of_the_base_s_docstring() -> None:
    """A subclass's docstring describes only what it adds; the base describes the rest."""
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x", response_model=Holder)
    def route() -> None:
        """Show the things."""

    schemas = _app_with(router)["components"]["schemas"]
    big = schemas["BigThingOut"]["properties"]
    assert big["extra"]["description"] == "The more."
    assert big["name"]["description"] == "The thing's name, unique."
    holder = schemas["Holder"]["properties"]
    assert holder["things"]["description"] == "The things."
    assert holder["reply"]["description"] == "Sent as ``reply``."  # a field's alias
    assert holder["seen"]["description"] == "Answered as ``seen``."


def test_a_body_schema_written_in_place_is_described_too() -> None:
    """The CI-token exchange puts its body's schema in place, not in the components (#883).

    Its description kept the numpydoc section, and its fields had no text.
    """
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.post(
        "/x",
        status_code=204,
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": ThingIn.model_json_schema()}},
            }
        },
    )
    def route() -> None:
        """Take a thing read by hand."""

    body = _app_with(router)["paths"]["/x"]["post"]["requestBody"]["content"]
    schema = body["application/json"]["schema"]
    assert schema["description"] == (
        "Request body for a thing.\n\nSent by the web interface and the CLI."
    )
    assert schema["properties"]["name"]["description"] == "The thing's name, unique."


def test_the_text_is_read_once_when_the_document_is_first_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Building an app reads no docstring; its first document does, and a rebuilt one says the same.

    An app that never builds its document (every test with a client, a server nobody asks for
    `/openapi.json`) does not pay the 10 ms of reading the text.
    """
    reads: list[object] = []
    models = routing._models
    monkeypatch.setattr(routing, "_models", lambda routes: reads.append(routes) or models(routes))
    router = APIRouter(route_class=AuthenticateFirstRoute)

    @router.get("/x/{name}")
    def route(name: str) -> None:
        """Show the thing.

        Parameters
        ----------
        name
            The thing's name.
        """

    app = FastAPI()
    app.include_router(router)
    describe_openapi(app, [router])
    assert reads == []
    first = app.openapi()
    app.openapi_schema = None  # FastAPI keeps its document; build it afresh
    second = app.openapi()
    assert len(reads) == 1
    assert second == first
    assert (
        second["paths"]["/x/{name}"]["get"]["parameters"][0]["description"] == "The thing's name."
    )
