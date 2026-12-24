"""The error answers every platform route can document, in one place.

The server answers a refused or failed call with a JSON body of ``detail`` and ``code``, and a few
optional fields (`ErrorOut`, `lakana_server.errors`). A route lists the statuses it can return with
`errors`, so that the OpenAPI document describes them without each route repeating the same
dictionaries. A 429 is documented on every route, whether it names one or not
(`document_every_route`).
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, Field


class ProblemOut(BaseModel):
    """One thing wrong with a request that does not fit its route.

    Parameters
    ----------
    field
        Where: the dotted path in the request body (``columns.0.name``), the parameter's name, or
        ``body`` for the body as a whole.
    message
        What is wrong with it.
    """

    field: str
    message: str


class ErrorOut(BaseModel):
    """The body of an error answer of the platform API.

    Parameters
    ----------
    detail
        What went wrong and, where there is one, what to do next.
    code
        The error's stable name in lower snake case, such as ``not_found`` or
        ``model_commit_task_only``: the field a client tells refusals apart by. A code is never
        renamed; new codes may appear, so a client treats one it does not know by the status.
    reason
        Why a browser session ended (``idle``, ``lifetime``, ``sign_out``, ...), only on the 401
        of an ended session (`session_ended`); why a secret may not be named or moved
        (``secret_not_bound_to_entry``, ``url_moves_bound_secret``, ...) on the 403
        `secret_binding_refused`; why the identity provider's sign-in was refused, on the 403
        `oidc_sign_in_refused`; absent otherwise.
    state
        Why a sign-in link cannot be used (``used``, ``expired``, ``withdrawn``, ``unknown``),
        only on the 410 `link_unusable`; absent otherwise.
    field
        The field of the request body the error concerns (such as ``name``, ``url`` or
        ``credential_secret``), where the server knows it, so a form can show the message beside
        that field; absent when the error concerns the whole request.
    problems
        Everything wrong with a request that does not fit its route, only on the 422
        `invalid_request`; `detail` says the same in one sentence.
    """

    detail: str = Field(description="What went wrong and, where there is one, what to do next.")
    code: str = Field(
        description=(
            "The error's stable name in lower snake case, such as `not_found` or "
            "`model_commit_task_only`. A code is never renamed; new codes may appear, so treat "
            "one you do not know by the status."
        ),
    )
    reason: str | None = Field(
        default=None,
        description=(
            "Why a browser session ended (`idle`, `lifetime`, `sign_out`, ...), with the code "
            "`session_ended`; why a secret may not be named or moved "
            "(`secret_not_bound_to_entry`, `url_moves_bound_secret`, ...), with "
            "`secret_binding_refused`; why the identity provider's sign-in was refused, with "
            "`oidc_sign_in_refused`."
        ),
    )
    state: str | None = Field(
        default=None,
        description=(
            "Why a sign-in link cannot be used (`used`, `expired`, `withdrawn`, `unknown`); "
            "only with the code `link_unusable`."
        ),
    )
    field: str | None = Field(
        default=None,
        description=(
            "The field of the request body the error concerns (such as `name`, `url` or "
            "`credential_secret`), where the server knows it; absent for the whole request."
        ),
    )
    problems: list[ProblemOut] | None = Field(
        default=None,
        description=(
            "Everything wrong with a request that does not fit its route, each with its field; "
            "only with the code `invalid_request`."
        ),
    )


ERROR_MEANING: dict[int, str] = {
    400: "The client closed the connection before the request body arrived in full.",
    401: (
        "Not signed in: the token or browser session is missing, wrong, expired or revoked; an "
        "ended session says why in `reason`."
    ),
    403: "Signed in, but not allowed to do this; the message says why and what to do next.",
    404: "What the request names does not exist, or the caller may not know that it does.",
    408: "No part of the request body arrived within the read timeout.",
    409: "The request conflicts with the current state; the message says what to change.",
    410: (
        "The sign-in link cannot be used: `state` says whether it was used, expired, withdrawn "
        "or is not known; ask for a new link."
    ),
    413: "The request body is larger than the server accepts.",
    415: (
        "The request body is of a type the server does not accept; the message names the ones "
        "it does."
    ),
    429: (
        "Over a limit the server keeps for you, your token or your address, such as one result "
        "page at a time; ask again after the seconds in `Retry-After`. Nothing was done."
    ),
    502: (
        "A service behind the server, such as the environment's storage, refused it; the message "
        "says what to fix. Asking again does not help until then."
    ),
    503: "The server cannot do this right now; ask again after the time in `Retry-After`.",
}
"""The meaning of each status the platform API documents besides 422, by status code."""


def errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    """Describe error answers for a route's ``responses``.

    Parameters
    ----------
    *codes
        The statuses the route can return, each one of `ERROR_MEANING`.

    Returns
    -------
    dict
        The ``responses`` entries, each with its meaning and the `ErrorOut` body.

    Raises
    ------
    KeyError
        If a code has no meaning in `ERROR_MEANING`; add it there first.
    """
    return {code: {"model": ErrorOut, "description": ERROR_MEANING[code]} for code in codes}


RETRY_AFTER_HEADER: dict[str, Any] = {
    "description": "The whole seconds to wait before asking again.",
    "schema": {"type": "integer", "minimum": 0},
}
"""The `Retry-After` header of a documented 429, as an OpenAPI header object."""


def document_every_route(document: dict[str, Any]) -> None:
    """Document the 429 and the 422 of each operation of the platform API (`/api/`).

    Any route may answer 429 for a limit the server keeps; documenting it on every route keeps a
    later limit (#396) additive (#974). The entry has the meaning of `ERROR_MEANING`,
    `RETRY_AFTER_HEADER` and the `ErrorOut` body, also where a route names 429 with `errors`.
    A 422, which FastAPI documents with a body of its own, gets the `ErrorOut` body the server
    sends; FastAPI's two schemas go once nothing names them.

    Parameters
    ----------
    document
        The OpenAPI document, changed in place.
    """
    schemas = document.setdefault("components", {}).setdefault("schemas", {})
    described = ErrorOut.model_json_schema(ref_template="#/components/schemas/{model}")
    for name, schema in described.pop("$defs", {}).items():
        schemas.setdefault(name, schema)
    schemas.setdefault("ErrorOut", described)
    body = {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorOut"}}}
    for path, item in document.get("paths", {}).items():
        if not path.startswith("/api/"):
            continue  # the Iceberg REST catalog follows its own specification
        for operation in item.values():
            responses = operation.setdefault("responses", {})
            if "422" in responses:
                responses["422"]["content"] = body
            responses["429"] = {
                "description": ERROR_MEANING[429],
                "headers": {"Retry-After": RETRY_AFTER_HEADER},
                "content": body,
            }
    for name in ("HTTPValidationError", "ValidationError"):
        if f'"#/components/schemas/{name}"' not in json.dumps(document):
            schemas.pop(name, None)
