"""The error answers every platform route can document, in one place.

The server answers a refused or failed call with a JSON body of ``detail``, ``type`` and ``code``
(`lakana_server.errors`). A route lists the statuses it can return with `errors`, so that the
OpenAPI document describes them without each route repeating the same dictionaries. A 429 is
documented on every route, whether it names one or not (`document_every_route`).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ErrorOut(BaseModel):
    """The body of an error answer of the platform API.

    Parameters
    ----------
    detail
        What went wrong and, where there is one, what to do next.
    type
        The name of the kind of error, for a client that wants to tell them apart.
    code
        The error's stable name in lower snake case, such as ``not_found`` or
        ``model_commit_task_only``: the field a client tells refusals apart by. A code is never
        renamed; new codes may appear, so a client treats one it does not know by the status.
    reason
        Why a browser session ended (``idle``, ``lifetime``, ``sign_out``, ...), only on the 401
        of an ended session (`SessionEndedError`); why a secret may not be named or moved
        (``secret_not_bound_to_entry``, ``url_moves_bound_secret``, ...) on the 403 of
        `SecretBindingRefused`; absent otherwise.
    state
        Why a sign-in link cannot be used (``used``, ``expired``, ``withdrawn``, ``unknown``),
        only on the 410 of `LinkUnusableError`; absent otherwise.
    field
        The field of the request body the error concerns (such as ``name``, ``url`` or
        ``credential_secret``), where the server knows it, so a form can show the message beside
        that field; absent when the error concerns the whole request.
    """

    detail: str = Field(description="What went wrong and, where there is one, what to do next.")
    type: str = Field(description="The name of the kind of error, such as `NotFoundError`.")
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
            "Why a browser session ended (`idle`, `lifetime`, `sign_out`, ...), with "
            "`SessionEndedError`; why a secret may not be named or moved "
            "(`secret_not_bound_to_entry`, `url_moves_bound_secret`, ...), with "
            "`SecretBindingRefused`."
        ),
    )
    state: str | None = Field(
        default=None,
        description=(
            "Why a sign-in link cannot be used (`used`, `expired`, `withdrawn`, `unknown`); "
            "only with `LinkUnusableError`."
        ),
    )
    field: str | None = Field(
        default=None,
        description=(
            "The field of the request body the error concerns (such as `name`, `url` or "
            "`credential_secret`), where the server knows it; absent for the whole request."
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
        "Too many requests, over a limit the server keeps (today only the sign-in routes have "
        "one); ask again after the seconds in `Retry-After`."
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
    """Document a 429 with `Retry-After` on each operation of the platform API (`/api/`).

    Any route may answer 429 for a limit the server keeps. Today only the sign-in routes have
    one; documenting it on every route keeps a later limit (#396) additive (#974). The entry has
    the meaning of `ERROR_MEANING`, `RETRY_AFTER_HEADER` and the `ErrorOut` body, also where a
    route names 429 with `errors`.

    Parameters
    ----------
    document
        The OpenAPI document, changed in place.
    """
    schemas = document.setdefault("components", {}).setdefault("schemas", {})
    schemas.setdefault(
        "ErrorOut", ErrorOut.model_json_schema(ref_template="#/components/schemas/{model}")
    )
    for path, item in document.get("paths", {}).items():
        if not path.startswith("/api/"):
            continue  # the Iceberg REST catalog follows its own specification
        for operation in item.values():
            operation.setdefault("responses", {})["429"] = {
                "description": ERROR_MEANING[429],
                "headers": {"Retry-After": RETRY_AFTER_HEADER},
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/ErrorOut"}}
                },
            }
