"""HTTP transport: request construction, retries, and error mapping.

Requests are always sent with paths relative to the underlying
`httpx.Client`'s own `base_url` — never as absolute URLs built from
`config.url` — so a caller-supplied `httpx.Client` (for example Starlette's
`TestClient`, whose `base_url` is `http://testserver`) is used exactly as
given.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from typing import Any, NamedTuple, Protocol, TypeVar, cast
from urllib.parse import quote

import httpx

from lakana._config import ResolvedConfig
from lakana._models import Page
from lakana._routes import Route
from lakana._shown_url import query_mark, without_credentials
from lakana._version import resolve_version
from lakana.errors import (
    ConfigError,
    InvalidResponse,
    LakanaConnectionError,
    LakanaError,
    NotFound,
    ServerBusy,
    ValidationError,
    _raise_for_response,
    reworded,
)

_RETRY_BACKOFFS_SECONDS: tuple[float, ...] = (0.0, 0.2, 0.4)
_FORBIDDEN_PATH_PARAM_VALUES = frozenset({"", ".", "..", "/"})

BUSY_ATTEMPTS = 5
"""Times a request is sent when the server answers that it is busy (a file upload: any 503;
beginning an upload: the server's own busy 503; reading a result page: its code
``result_page_limit``)."""

BUSY_BACKOFF_SECONDS = 1.0
"""Seconds waited after a busy answer before sending again when it has no usable `Retry-After`."""

TURN_ATTEMPTS = 3
"""Times a request is sent when the server answers that its turn did not come (`TURN_CODE`); the
server has let each of them wait first, 10 seconds by default."""

TURN_CODE = "server_busy"
"""The code of a 503 for a request that the server never began, so that sending it again is safe
for a write too. A 503 with another code, or of a proxy, may follow work that was done."""

CLIENT_VERSION_HEADER = "X-Lakana-Client-Version"
"""The header that names this SDK's version on every request: a server older than the client's
``major.minor`` refuses it in words (`lakana.errors.ServerTooOld`) instead of failing later."""

_CLIENT_VERSION = resolve_version()

RETRY_AFTER_CAP_SECONDS = 10.0
"""Longest wait a `Retry-After` can make before a request is sent again (the server's
storage-unavailable answer says 5)."""


def wait(seconds: float) -> None:
    """Wait before asking again; the one place the SDK sleeps between attempts.

    Parameters
    ----------
    seconds
        How long.
    """
    time.sleep(seconds)


def retry_wait(exc: LakanaError) -> float:
    """Say how long to wait before sending a request again after a busy answer.

    Parameters
    ----------
    exc
        What the server (or a proxy) answered.

    Returns
    -------
    float
        The error's `retry_after`, at most `RETRY_AFTER_CAP_SECONDS`, else
        `BUSY_BACKOFF_SECONDS` when the answer named no whole seconds.
    """
    if exc.retry_after is None:
        return BUSY_BACKOFF_SECONDS
    return min(exc.retry_after, RETRY_AFTER_CAP_SECONDS)


def server_connection(url: str) -> tuple[httpx.URL, httpx.BasicAuth | None]:
    """Split the server's address into the URL requests are built on and its credentials.

    httpx logs the URL of every request, so the user and password must not be in it. As the
    client's basic authentication they are sent as httpx sends them from a URL: decoded, and in
    place of any other ``Authorization`` header.

    Parameters
    ----------
    url
        The address a person gave or stored.

    Returns
    -------
    tuple
        The URL without user and password, and the authentication, if any.

    Raises
    ------
    ConfigError
        If the address has a query or a fragment, cannot be read, or its host name cannot be
        looked up. httpx's own text is left out, with its traceback: it quotes the part it
        stumbled over, which may be a password.
    """
    mark = query_mark(url)
    if mark is not None:
        raise ConfigError(
            f"The server's address must end before the `{mark}`: leave that and the rest out."
        )
    try:
        given = httpx.URL(url)
        # What a connection does first, there with an error that is no `httpx.HTTPError`.
        given.raw_host.decode("ascii").encode("idna")
        _ = given.host  # decodes a name that is already encoded (``xn--...``)
        username, password = given.username, given.password
        base = given.copy_with(username=None, password=None)
    except (httpx.InvalidURL, ValueError):
        raise ConfigError(
            "The server's address is not a valid URL. Write it like "
            "https://lakana.example.com or http://localhost:8000."
        ) from None
    return base, httpx.BasicAuth(username, password) if username or password else None


def _undecodable(address: str, exc: httpx.DecodingError) -> InvalidResponse:
    """Build the error for a body whose Content-Encoding does not match its bytes.

    Parameters
    ----------
    address
        The server's address, as it is shown.
    exc
        What httpx raised while decoding.

    Returns
    -------
    InvalidResponse
        A message that names the server and the next step; it never carries the body.
    """
    return InvalidResponse(
        f"The answer from {address} could not be decoded "
        f"({type(exc).__name__}): its Content-Encoding does not match its body. Check the URL "
        "and any proxy between you and the server."
    )


def _format_path(template: str, path_params: Mapping[str, str] | None) -> str:
    """Fill a route's path template with URL-quoted path parameters.

    Parameters
    ----------
    template
        The route's path template, e.g. `"/api/v1/environments/{name}"`.
    path_params
        Values to substitute into the template's `{placeholders}`.

    Returns
    -------
    str
        The filled, quoted path.

    Raises
    ------
    ValidationError
        If a value is empty, `"."`, `".."`, `"/"`, or otherwise contains a
        `/` — none of which a real resource name ever contains, and any of
        which could otherwise turn one path segment into a dot-segment or
        an extra segment that `httpx`/the server would normalise or route
        differently than intended.
    """
    if not path_params:
        return template
    quoted = {}
    for key, value in path_params.items():
        if value in _FORBIDDEN_PATH_PARAM_VALUES or "/" in value:
            raise ValidationError(f"Invalid path parameter {key!r}: {value!r}")
        quoted[key] = quote(value, safe="")
    return template.format(**quoted)


def check_environment(environment: object) -> None:
    """Refuse an empty environment where none at all means every environment.

    Parameters
    ----------
    environment
        What the caller gave; `None` for every environment.

    Raises
    ------
    ValidationError
        For an empty or blank text, which is a missing value and no wish for every environment.
    """
    if isinstance(environment, str) and not environment.strip():
        raise ValidationError(
            "The environment is empty. Name one, such as 'dev' (a variable that is not set often "
            "ends up as an empty text), or leave it out to ask for every environment."
        )


def query_params(**params: object) -> dict[str, object]:
    """Build query parameters, omitting any left unset.

    Parameters
    ----------
    **params
        Candidate query parameter values.

    Returns
    -------
    dict of str to object
        Only the entries whose value is not `None` — `httpx` would
        otherwise send a `None` value as the literal empty string rather
        than omitting the parameter.

    Raises
    ------
    ValidationError
        If `environment` is given and empty (`check_environment`).
    """
    check_environment(params.get("environment"))
    return {key: value for key, value in params.items() if value is not None}


_T = TypeVar("_T")
_T_co = TypeVar("_T_co", covariant=True)


class _PageLike(Protocol[_T_co]):
    """What a page of a paged list has: its rows and the cursor of the next page."""

    @property
    def items(self) -> Sequence[_T_co]:
        """The rows of the page."""

    @property
    def next_cursor(self) -> str | None:
        """The cursor of the next page, or `None` on the last."""


def _next_cursor(cursor: str, seen: set[str]) -> str:
    """Record a page's cursor, refusing one a server has sent before.

    Parameters
    ----------
    cursor
        The `next_cursor` of the page just read.
    seen
        The cursors of the earlier pages; receives `cursor`.

    Returns
    -------
    str
        `cursor`.

    Raises
    ------
    InvalidResponse
        If the server sent this cursor before, so that paging would never end.
    """
    if cursor in seen:
        raise InvalidResponse(
            "The server sent the same page cursor twice, so the list would never end. "
            "Check the URL, or upgrade the server and the SDK to matching releases."
        )
    seen.add(cursor)
    return cursor


_ROUTE_NOT_FOUND = "route_not_found"
"""The code of the 404 for a path the server does not have."""


def is_missing_route(exc: NotFound) -> bool:
    """Tell a 404 for a route the server does not have from one for a missing object.

    Parameters
    ----------
    exc
        The 404.

    Returns
    -------
    bool
        `True` for the server's code ``route_not_found``, or the bare ``Not Found`` of an
        older server's router, whatever its code.
    """
    return exc.code == _ROUTE_NOT_FOUND or exc.detail == "Not Found"


@contextlib.contextmanager
def route_of_a_newer_server(route: str, instead: str) -> Generator[None]:
    """Say that the server is too old when it does not have a route.

    A 404 about an object (an unknown environment, say) has a code of its own and is left as
    it is; `is_missing_route` tells the two apart.

    Parameters
    ----------
    route
        The route, as ``GET /api/v1/...``.
    instead
        What the caller can do on that server, after "Upgrade the server, or".

    Yields
    ------
    None
        While the request is sent.

    Raises
    ------
    lakana.errors.NotFound
        With a sentence naming the route and the upgrade and the server's own code, for a
        missing route.
    """
    try:
        yield
    except NotFound as exc:
        if not is_missing_route(exc):
            raise
        problem = reworded(
            exc,
            f"This server does not have {route}; it is older than this lakana package. "
            f"Upgrade the server, or {instead}.",
        )
        raise problem from exc


_MOST_EMPTY_PAGES = 100
"""How many pages without an entry may follow each other before a list counts as endless."""


def every_page(fetch: Callable[[str | None], _PageLike[_T_co]]) -> Iterator[_T_co]:
    """Yield every row of a paged list, fetching one page after the other.

    Parameters
    ----------
    fetch
        Reads the page that starts at a cursor (`None` for the first).

    Yields
    ------
    object
        Each row, once, in the list's order.

    Raises
    ------
    InvalidResponse
        If the server sends a cursor again, or page after page without an entry, so that paging
        would never end.
    """
    cursor: str | None = None
    seen: set[str] = set()
    empty = 0
    while True:
        page = fetch(cursor)
        yield from page.items
        if page.next_cursor is None:
            return
        cursor = _next_cursor(page.next_cursor, seen)
        empty = 0 if page.items else empty + 1
        if empty >= _MOST_EMPTY_PAGES:
            raise InvalidResponse(
                f"The server sent {_MOST_EMPTY_PAGES} empty pages in a row, so the list might "
                "never end. Check the URL, or upgrade the server and the SDK to matching releases."
            )


class JsonPage(NamedTuple):
    """One page of a list, as the server sent it."""

    items: list[Any]
    """The entries of the page, decoded."""
    next_cursor: str | None
    """The cursor of the next page, or `None` on the last."""
    body: dict[str, Any]
    """The whole body, for a list that says more than its entries."""


WHOLE_LIST_PAGE = 1000
"""The most entries the server sends at once, for reading a list to its end."""


def json_page(response: httpx.Response, what: str = "this request") -> JsonPage:
    """Read one page of a list, or say that the server did not answer like a server.

    Parameters
    ----------
    response
        The answer of a list route.
    what
        What was asked, for the message.

    Returns
    -------
    JsonPage
        The entries and the cursor of the next page.

    Raises
    ------
    InvalidResponse
        If the body is not ``{"items": [...], "next_cursor": ...}``.
    """
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        items, cursor = body.get("items"), body.get("next_cursor", 0)
        if isinstance(items, list) and (cursor is None or isinstance(cursor, str)):
            return JsonPage(items, cursor, body)
    raise InvalidResponse(
        f"The server's answer to {what} was not what a Lakana server sends. Check the URL, or "
        "upgrade the server and the SDK to matching releases."
    )


def page_of(
    response: httpx.Response, build: Callable[[Any], _T], what: str = "this request"
) -> Page[_T]:
    """Read one page of a list into the SDK's objects.

    Parameters
    ----------
    response
        The answer of a list route.
    build
        Builds one entry from its JSON.
    what
        What was asked, for the message about an odd answer.

    Returns
    -------
    Page
        The entries and the cursor of the next page.

    Raises
    ------
    InvalidResponse
        If the body is not ``{"items": [...], "next_cursor": ...}``.
    """
    page = json_page(response, what)
    return Page(items=[build(item) for item in page.items], next_cursor=page.next_cursor)


def request_list(
    transport: HttpTransport,
    *,
    one: Route,
    every: Route,
    environment: str | None,
    params: Mapping[str, object],
    instead: str,
) -> httpx.Response:
    """Ask for a page of an environment's list, or of the list of every environment.

    Parameters
    ----------
    transport
        The transport to send the request through.
    one
        The list of one environment; its only path parameter is the environment.
    every
        The list over every environment the caller may read.
    environment
        The environment; `None` for every one.
    params
        The query, without the environment.
    instead
        What the caller can do on a server without `every`, after "Upgrade the server, or".

    Returns
    -------
    httpx.Response
        The answer.

    Raises
    ------
    ValidationError
        If `environment` is empty: a missing value must not ask for every environment.
    lakana.errors.NotFound
        If the environment does not exist, or, with a sentence saying so, if the server is
        older than this package and does not have `every`.
    """
    check_environment(environment)
    if environment is not None:
        key = one.path.partition("{")[2].partition("}")[0]
        return transport.request(one, path_params={key: environment}, params=params)
    with route_of_a_newer_server(f"{every.method} {every.path}", instead):
        return transport.request(every, params=params)


def whole_list(
    transport: HttpTransport,
    route: Route,
    *,
    path_params: Mapping[str, str] | None = None,
    params: Mapping[str, object] | None = None,
    what: str = "this request",
) -> JsonPage:
    """Read a list to its end, however many pages it has.

    Parameters
    ----------
    transport
        The transport to send the requests through.
    route
        The list's route.
    path_params
        Values for the route's path template.
    params
        The list's filters and sort; not `limit` or `cursor`.
    what
        What was asked, for the message about an odd answer.

    Returns
    -------
    JsonPage
        Every entry; `body` is the first page's.
    """
    first: list[JsonPage] = []

    def fetch(cursor: str | None) -> JsonPage:
        """Read the page that starts at a cursor.

        Parameters
        ----------
        cursor
            The cursor, or `None` for the first page.

        Returns
        -------
        JsonPage
            The page.
        """
        asked = {**(params or {}), "limit": WHOLE_LIST_PAGE}
        if cursor is not None:
            asked["cursor"] = cursor
        page = json_page(transport.request(route, path_params=path_params, params=asked), what)
        first.append(page) if not first else None
        return page

    items = list(every_page(fetch))
    return JsonPage(items, None, first[0].body)


def csv_param(values: str | Sequence[str] | None) -> str | None:
    """Join the values of a filter that takes several into the comma-separated form.

    Parameters
    ----------
    values
        One value, several, or `None` for no filter.

    Returns
    -------
    str or None
        ``"failed,cancelled"``; `None` when no value is given, so the filter is left out.
    """
    if values is None:
        return None
    joined = values if isinstance(values, str) else ",".join(values)
    return joined or None


class HttpTransport:
    """Sends authenticated HTTP requests and maps errors to SDK exceptions.

    Parameters
    ----------
    config
        The resolved URL and token.
    timeout
        Request timeout in seconds, used only when this transport builds
        its own `httpx.Client`.
    verify
        TLS verification setting, used only when this transport builds its
        own `httpx.Client`.
    http_client
        An existing `httpx.Client` to use instead of building one — for
        example Starlette's `TestClient`. Used exactly as given; requests
        are sent with paths relative to its own `base_url`. Ownership stays
        with the caller: `close()` never closes a client supplied this way.
    """

    def __init__(
        self,
        config: ResolvedConfig,
        *,
        timeout: float = 30.0,
        verify: bool | str = True,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._config = config
        self._owns_client = http_client is None
        if http_client is not None:
            self._client = http_client
        else:
            base_url, auth = server_connection(config.url)
            self._client = httpx.Client(
                base_url=base_url, auth=auth, timeout=timeout, verify=verify
            )

    @contextlib.contextmanager
    def _errors_of_the_server(self) -> Generator[None]:
        """Turn httpx's errors into the SDK's, and note on each which address was asked.

        The command line says from the note which address may be wrong.

        Yields
        ------
        None
            Send the request inside the `with` block.

        Raises
        ------
        LakanaConnectionError
            If the server could not be reached.
        InvalidResponse
            If the body cannot be decoded.
        LakanaError
            As it was raised inside the block.
        """
        error: LakanaError
        address = without_credentials(self._config.url)
        try:
            yield
        except LakanaError as exc:
            exc._server_address = address
            raise
        except httpx.TransportError as exc:
            error = LakanaConnectionError(f"Could not reach {address}: {type(exc).__name__}")
            error._server_address = address
            raise error from exc
        except httpx.DecodingError as exc:
            error = _undecodable(address, exc)
            error._server_address = address
            raise error from exc

    def request(
        self,
        route: Route,
        *,
        path_params: Mapping[str, str] | None = None,
        params: Mapping[str, object] | None = None,
        json: object | None = None,
        content: bytes | Iterator[bytes] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
        retry: bool = True,
        authenticated: bool = True,
    ) -> httpx.Response:
        """Send one request for a route and raise on a non-2xx response.

        Parameters
        ----------
        route
            The method and path template to send.
        path_params
            Values to substitute into the route's path template.
        params
            Query parameters.
        json
            A JSON request body.
        content
            A raw request body, e.g. an Arrow IPC stream.
        headers
            Additional headers, merged over the default `Authorization` and
            `X-Lakana-Client-Version` headers (and taking precedence over them, for the same
            header name).
        timeout
            A per-request timeout override, in seconds. `None` (the
            default) uses this transport's own configured timeout
            (`Client(timeout=...)`), the same as omitting the argument to
            `httpx.Client.request` entirely — passed on only when given, so
            a caller that wants the transport's default never has to know
            what it is.
        retry
            Whether the request is sent again when that is safe (the default): a `GET` after a
            transport error, and any request the server answered with 503 and `TURN_CODE`, unless
            its body is an iterator, which can be read only once. `False` sends it exactly once.
        authenticated
            Whether to send the token (the default). `False` sends no `Authorization`
            header, for the one route that takes no credential (the CI token exchange).

        Returns
        -------
        httpx.Response
            The successful response.

        Raises
        ------
        ValidationError
            If a path parameter's value is unsafe to place in a URL path
            (see `_format_path`).
        LakanaError
            Mapped from a non-2xx response by `_raise_for_response`.
        ServerBusy
            If the server is busy, and still is at the last attempt where it is asked again.
        LakanaConnectionError
            If the server could not be reached.
        InvalidResponse
            If the body cannot be decoded (its Content-Encoding does not match its bytes).
        """
        path = _format_path(route.path, path_params)
        request_headers = {CLIENT_VERSION_HEADER: _CLIENT_VERSION}
        if authenticated:
            request_headers["Authorization"] = f"Bearer {self._config.token}"
        if headers:
            request_headers.update(headers)
        send = self._send_with_retry if route.method == "GET" and retry else self._send_once
        repeatable = retry and (content is None or isinstance(content, bytes))
        left = TURN_ATTEMPTS if repeatable else 1
        while True:
            left -= 1
            try:
                with self._errors_of_the_server():
                    response = send(
                        route.method,
                        path,
                        params=params,
                        json=json,
                        content=content,
                        headers=request_headers,
                        timeout=timeout,
                    )
                    _raise_for_response(response)
                return response
            except ServerBusy as exc:
                if not left or exc.code != TURN_CODE:
                    raise
                pause = retry_wait(exc)
            wait(pause)

    @contextlib.contextmanager
    def stream(
        self,
        route: Route,
        *,
        path_params: Mapping[str, str] | None = None,
        params: Mapping[str, object] | None = None,
        timeout: float | None = None,
    ) -> Generator[Iterator[bytes]]:
        """Send one request and offer its body in pieces, never as a whole.

        The request is sent again only when the server answered that it was not begun
        (`TURN_CODE`). A body that broke half way is the caller's to start again, from the
        beginning.

        Parameters
        ----------
        route
            The method and path template.
        path_params
            Values for the path template.
        params
            Query parameters.
        timeout
            A per-request timeout override, in seconds (httpx applies it to each connect and
            read, not to the whole body).

        Yields
        ------
        Iterator of bytes
            The body's pieces. Read them inside the `with` block.

        Raises
        ------
        ValidationError
            If a path parameter's value is unsafe to place in a URL path.
        LakanaError
            Mapped from a non-2xx response, whose body is read first.
        ServerBusy
            If the server is busy, and still is at the last attempt where it is asked again.
        LakanaConnectionError
            If the server could not be reached, or the connection broke before the body ended
            (httpx then says the body was incomplete): a body that was cut off is never taken
            for a short one that finished.
        InvalidResponse
            If the body cannot be decoded (its Content-Encoding does not match its bytes).
        """
        path = _format_path(route.path, path_params)
        headers = {
            "Authorization": f"Bearer {self._config.token}",
            CLIENT_VERSION_HEADER: _CLIENT_VERSION,
        }
        extra: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
        left = TURN_ATTEMPTS
        while True:
            left -= 1
            with (
                self._errors_of_the_server(),
                self._client.stream(
                    route.method, path, params=cast(Any, params), headers=headers, **extra
                ) as response,
            ):
                if response.is_success:
                    yield response.iter_bytes()
                    return
                response.read()
                try:
                    _raise_for_response(response)
                except ServerBusy as exc:
                    if not left or exc.code != TURN_CODE:
                        raise
                    pause = retry_wait(exc)
            wait(pause)

    def _send_once(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, object] | None,
        json: object | None,
        content: bytes | Iterator[bytes] | None,
        headers: Mapping[str, str],
        timeout: float | None,
    ) -> httpx.Response:
        """Send a single request; `_errors_of_the_server` turns httpx's errors into the SDK's.

        Parameters
        ----------
        method
            The HTTP method.
        path
            The path, relative to the client's `base_url`.
        params
            Query parameters.
        json
            A JSON request body.
        content
            A raw request body.
        headers
            Request headers.
        timeout
            A per-request timeout override in seconds, or `None` to use
            this transport's own configured timeout.

        Returns
        -------
        httpx.Response
            The response.
        """
        extra: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
        return self._client.request(
            method,
            path,
            params=cast(Any, params),
            json=json,
            content=content,
            headers=headers,
            **extra,
        )

    def _send_with_retry(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, object] | None,
        json: object | None,
        content: bytes | Iterator[bytes] | None,
        headers: Mapping[str, str],
        timeout: float | None,
    ) -> httpx.Response:
        """Send a request, retrying on transport errors with backoff.

        Parameters
        ----------
        method
            The HTTP method.
        path
            The path, relative to the client's `base_url`.
        params
            Query parameters.
        json
            A JSON request body.
        content
            A raw request body.
        headers
            Request headers.
        timeout
            A per-request timeout override in seconds, or `None` to use
            this transport's own configured timeout.

        Returns
        -------
        httpx.Response
            The response from the first attempt that succeeds.

        Raises
        ------
        LakanaConnectionError
            If every attempt fails.
        """
        extra: dict[str, Any] = {} if timeout is None else {"timeout": timeout}
        last_exc: httpx.TransportError | None = None
        for backoff in _RETRY_BACKOFFS_SECONDS:
            if backoff:
                time.sleep(backoff)
            try:
                return self._client.request(
                    method,
                    path,
                    params=cast(Any, params),
                    json=json,
                    content=content,
                    headers=headers,
                    **extra,
                )
            except httpx.TransportError as exc:
                last_exc = exc
        raise LakanaConnectionError(
            f"Could not reach {without_credentials(self._config.url)}: {type(last_exc).__name__}"
        ) from last_exc

    def close(self) -> None:
        """Close the underlying `httpx.Client`, if this transport built it.

        A caller-supplied `http_client` is never closed here — the caller
        that constructed it owns its lifecycle.
        """
        if self._owns_client:
            self._client.close()
