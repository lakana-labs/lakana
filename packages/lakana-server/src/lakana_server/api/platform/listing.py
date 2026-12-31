"""What the list routes share: the page they answer, its `limit` and `cursor`, sort and filters.

Every list answers ``{"items": [...], "next_cursor": ...}`` and takes ``?limit=`` and
``?cursor=`` through one dependency, `Paging`. The cursor of a page is a position of the list,
written by `lakana_core.pagination`, behind a seal: a digest of the list's route and one of the
question (the path, the filters, the sort, who asks and, where a list reads texts, the language).
A cursor sent to another list, or with another question, is refused with 422, never read in the
wrong place.

The seal is no signature and grants nothing: a list checks what its reader may see on every page.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Annotated, Generic, TypeVar

from fastapi import Depends, Query, Request
from pydantic import BaseModel, Field, GetCoreSchemaHandler
from pydantic_core import core_schema

from lakana_core import pagination
from lakana_core.auth import PrincipalRef
from lakana_core.errors import CursorInvalidError, CursorMismatchError, ValidationError
from lakana_core.pagination import (
    BAD_CURSOR,
    CURSOR_MAX_LENGTH,
    LIST_LIMIT_DEFAULT,
    LIST_LIMIT_MAX,
    NAMESPACE_CURSOR_MAX_LENGTH,
    PLACE_CURSOR_MAX_LENGTH,
    SORT_ORDERS,
    TABLE_CURSOR_MAX_LENGTH,
    USAGE_CURSOR_MAX_LENGTH,
    page_in_order,
)
from lakana_server.deps import get_principal

_T = TypeVar("_T")

_LIST_SEAL = 8
"""The characters of a cursor that name its list: 48 bits of a digest."""

_SEAL = _LIST_SEAL + 12
"""The characters of a cursor before its position: its list's, then 72 bits of its question's."""

LONGEST_CURSOR = _SEAL + max(
    CURSOR_MAX_LENGTH,
    NAMESPACE_CURSOR_MAX_LENGTH,
    PLACE_CURSOR_MAX_LENGTH,
    TABLE_CURSOR_MAX_LENGTH,
    USAGE_CURSOR_MAX_LENGTH,
)
"""The longest cursor any list issues, and so the longest one a route takes."""

OTHER_LIST = (
    "The cursor belongs to another list. Start this one without `cursor`, and pass the "
    "`next_cursor` of a page only to continue that listing."
)
OTHER_QUESTION = (
    "The cursor belongs to this list with other filters, another sort, another language or "
    "another person signed in. Send the same parameters with every page (only `limit` may "
    "change) and one language, such as `lang` or the same `Accept-Language`, or start again "
    "without `cursor`."
)


class Page(BaseModel, Generic[_T]):
    """One page of a list.

    Parameters
    ----------
    items
        The entries of this page, at most `limit`.
    next_cursor
        Pass back as `?cursor=` with the same parameters for the next page; `null` on the last.
    """

    items: list[_T] = Field(description="The entries of this page, at most `limit`.")
    next_cursor: str | None = Field(
        description=(
            "Pass back as `?cursor=` with the same parameters for the next page; `null` on the "
            "last."
        )
    )


LimitParam = Annotated[
    int,
    Query(
        ge=1, le=LIST_LIMIT_MAX, description=f"The most entries of a page, 1 to {LIST_LIMIT_MAX:,}."
    ),
]
"""The `limit` of every list, `LIST_LIMIT_DEFAULT` when left out."""

CursorParam = Annotated[
    str | None,
    Query(
        max_length=LONGEST_CURSOR,
        description="The `next_cursor` of the previous page, sent with the same parameters.",
    ),
]
"""The `cursor` of every list."""


def _digest(parts: object, length: int) -> str:
    """Digest a JSON value into the characters a cursor holds.

    Parameters
    ----------
    parts
        What to digest.
    length
        How many base64url characters to keep.

    Returns
    -------
    str
        The first `length` characters of the SHA-256, base64url.
    """
    raw = hashlib.sha256(json.dumps(parts).encode()).digest()
    return base64.urlsafe_b64encode(raw).decode()[:length]


class Paging:
    """Where one request stands in its list: the page size, the position and the seal.

    Parameters
    ----------
    request
        The request: its route names the list, its path and query the question.
    principal
        Who asks.
    limit
        The page size.
    cursor
        The `next_cursor` of the previous page as the client sent it, or `None`.
    """

    def __init__(
        self, request: Request, principal: PrincipalRef, limit: int, cursor: str | None
    ) -> None:
        self.limit = limit
        self._sent = cursor
        self._route: str = request.scope["route"].path
        asked = sorted(
            pair
            for pair in request.query_params.multi_items()
            if pair[0] not in ("limit", "cursor")
        )
        self._asked: list[object] = [
            sorted((name, str(value)) for name, value in request.path_params.items()),
            asked,
            str(principal.id),
        ]
        self._list = _digest(self._route, _LIST_SEAL)
        self._question = _digest(self._asked, _SEAL - _LIST_SEAL)

    def in_languages(self, languages: Sequence[str]) -> Paging:
        """Make the reader's languages part of the question, for a list that reads texts.

        Without `lang` the language comes from the profile or the browser, which the path and
        the parameters do not show: a search in another language finds and orders other things.

        Parameters
        ----------
        languages
            The languages the request is answered in, most wanted first.

        Returns
        -------
        Paging
            This request's paging, for the same list and question in these languages only.
        """
        self._question = _digest([*self._asked, list(languages)], _SEAL - _LIST_SEAL)
        return self

    @property
    def cursor(self) -> str | None:
        """The position to resume after, once its seal is this list's and this question's.

        Returns
        -------
        str or None
            The position as `lakana_core.pagination` wrote it; `None` for the first page.

        Raises
        ------
        CursorInvalidError
            If the cursor is too short to hold a seal and a position.
        CursorMismatchError
            If it came from another list, other filters, another sort, language or person.
        """
        sent = self._sent
        if sent is None:
            return None
        if len(sent) <= _SEAL:
            raise CursorInvalidError(BAD_CURSOR)
        if sent[:_LIST_SEAL] != self._list:
            raise CursorMismatchError(OTHER_LIST)
        if sent[_LIST_SEAL:_SEAL] != self._question:
            raise CursorMismatchError(OTHER_QUESTION)
        return sent[_SEAL:]

    def next(self, position: str | None) -> str | None:
        """Seal the position of the next page.

        Parameters
        ----------
        position
            The position as `lakana_core.pagination` wrote it, or `None` on the last page.

        Returns
        -------
        str or None
            The `next_cursor` to answer.
        """
        return None if position is None else f"{self._list}{self._question}{position}"

    def cut(
        self,
        items: Sequence[_T],
        key_of: Callable[[_T], tuple[str, ...]],
        *,
        descending: bool = False,
    ) -> pagination.Page[_T]:
        """Cut this request's page out of a short list that was read whole.

        Parameters
        ----------
        items
            Every entry the reader may see, in any order.
        key_of
            An entry's key, which orders the list: unique, and the same from page to page.
        descending
            Whether the list runs from the largest key down.

        Returns
        -------
        lakana_core.pagination.Page
            The entries of the page, and its sealed `next_cursor`.
        """
        page = page_in_order(
            items,
            kind=self._route.rsplit("/", 1)[-1],
            key_of=key_of,
            limit=self.limit,
            cursor=self.cursor,
            descending=descending,
        )
        return pagination.Page(page.items, self.next(page.next_cursor))


def get_paging(
    request: Request,
    limit: LimitParam = LIST_LIMIT_DEFAULT,
    cursor: CursorParam = None,
    principal: PrincipalRef = Depends(get_principal),
) -> Paging:
    """Read a list request's `limit` and `cursor`.

    Parameters
    ----------
    request
        The request.
    limit
        The most entries of a page.
    cursor
        The `next_cursor` of the previous page.
    principal
        Who asks.

    Returns
    -------
    Paging
        Where the request stands in the list.
    """
    return Paging(request, principal, limit, cursor)


def refuse_old_parameters(texts: Mapping[str, str]) -> Callable[..., None]:
    """Build the check of a route that refuses the query parameters it took before.

    A parameter a route does not declare is ignored, so a request that still sends an old name
    would get the answer to another question. The OpenAPI document does not list the old names.

    Parameters
    ----------
    texts
        What to do instead, by old name: the sentence after "The parameter `<name>`".

    Returns
    -------
    callable
        A dependency for the route's ``dependencies``.
    """

    def check(request: Request, _: PrincipalRef = Depends(get_principal)) -> None:
        """Refuse a request that sends an old parameter, once its caller is known.

        Parameters
        ----------
        request
            The request.
        _
            Who asks, so that an unknown caller gets a 401 first.

        Raises
        ------
        ValidationError
            Naming the parameter, as `field` too, and what replaces it.
        """
        for name, text in texts.items():
            if name in request.query_params:
                refusal = ValidationError(f"The parameter `{name}` {text}")
                refusal.field = name
                raise refusal

    return check


def split_values(values: list[str]) -> list[str]:
    """Flatten a repeatable, comma-separated filter into its values.

    ``?status=failed&status=cancelled`` and ``?status=failed,cancelled`` both give
    ``["failed", "cancelled"]``.

    Parameters
    ----------
    values
        The values of the query parameter, as sent.

    Returns
    -------
    list of str
        Each non-empty, stripped value.
    """
    return [part.strip() for value in values for part in value.split(",") if part.strip()]


class OneOf:
    """The closed set of values of a query parameter, taken from what the server reads it with.

    As a parameter's annotation (``Annotated[str, OneOf(RUN_SORTS)]``) it makes the OpenAPI
    document declare the values as an enum and refuses any other with the 422 of a request that
    does not fit, which names the parameter and the values. Built from the list's own sort
    definition, the document cannot say anything else than the list does.

    Parameters
    ----------
    values
        The values; of a mapping, its keys.

    Notes
    -----
    A `Query(...)` for the same parameter goes into the `Annotated` too: FastAPI drops this
    annotation when the `Query` is the default value of a parameter without ``| None``.
    """

    def __init__(self, values: Iterable[str]) -> None:
        self.values = tuple(str(value) for value in values)

    def __get_pydantic_core_schema__(
        self, source: object, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        """Validate one of the values, and nothing else.

        Parameters
        ----------
        source
            The annotated type, `str`.
        handler
            Pydantic's handler, not asked: the values are the whole type.

        Returns
        -------
        pydantic_core.core_schema.CoreSchema
            The schema of the values.
        """
        return core_schema.literal_schema(list(self.values))


OrderParam = Annotated[str, OneOf(SORT_ORDERS)] | None
"""A list's `order`: ``asc`` or ``desc``; each route's docstring says which way is the default."""
