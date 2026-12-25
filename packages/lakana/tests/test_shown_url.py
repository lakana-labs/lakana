"""An address that carries a password: the SDK's errors and reprs never repeat it."""

from __future__ import annotations

import traceback
from collections.abc import Callable

import httpx
import pytest

import lakana
from lakana._config import ResolvedConfig
from lakana._shown_url import HIDDEN, NO_SCHEME, NOT_VALID, names_a_host, without_credentials

_URL = "https://user:s3cret@host:8443/path?token=s3cret#s3cret"
_SHOWN = "https://host:8443/path"


@pytest.mark.parametrize(
    ("given", "shown"),
    [
        (_URL, _SHOWN),
        ("https://s3cret@host", "https://host"),
        ("http://user:s3cret@[::1]:8000/", "http://[::1]:8000/"),
        ("http://localhost:8000", "http://localhost:8000"),
        ("lakana.example.com", "lakana.example.com"),
        ("http://[::1", NOT_VALID),
        ("http://user:s3cret@host:abc", NOT_VALID),
        ("http://user:s3cret", NOT_VALID),
        # The scheme is missing, or the password has an unescaped slash.
        ("user:s3cret@host/path", NO_SCHEME),
        ("user:s3cret", NO_SCHEME),
        ("1user:s3cret", NO_SCHEME),
        ("localhost:8000", NO_SCHEME),
        ("http:/user:s3cret@host", NOT_VALID),
        ("https://user:12/s3cret@host", HIDDEN),
        ("http://host/@team/x", HIDDEN),
        ("http://host/a;token=s3cret/b;x", "http://host/a/b"),
        ("http://host;token=s3cret/b", "http://host/b"),
        ("https://user:s3cret/x@host", NOT_VALID),
    ],
)
def test_an_address_is_shown_without_its_credentials(given: str, shown: str) -> None:
    """What stays is enough to recognise the server; an unreadable address is not repeated."""
    assert without_credentials(given) == shown


@pytest.mark.parametrize(
    ("url", "valid"),
    [
        ("http://host/@team/x", True),
        (_URL, True),
        ("http://[::1]:8000", True),
        ("http://[::1", False),
        ("http://host:abc", False),
        ("user:s3cret", False),
        ("lakana.example.com", False),
    ],
)
def test_whether_an_address_is_valid_does_not_depend_on_what_is_shown(
    url: str, valid: bool
) -> None:
    """An address that is not shown may still be a good one."""
    assert names_a_host(url) is valid


def _refuse(request: httpx.Request) -> httpx.Response:
    """Fail as a server that is down.

    Parameters
    ----------
    request
        The request.

    Raises
    ------
    httpx.ConnectError
        Always.
    """
    raise httpx.ConnectError("refused", request=request)


def _garble(request: httpx.Request) -> httpx.Response:
    """Answer with a body that is not what its Content-Encoding says.

    Parameters
    ----------
    request
        The request.

    Returns
    -------
    httpx.Response
        The answer.
    """
    return httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(b"not gzip")
    )


def _other(request: httpx.Request) -> httpx.Response:
    """Answer as something that is not a Lakana server.

    Parameters
    ----------
    request
        The request.

    Returns
    -------
    httpx.Response
        The answer.
    """
    return httpx.Response(200, text="hello")


@pytest.mark.parametrize("answer", [_refuse, _garble, _other])
def test_an_sdk_error_names_the_server_without_the_password(
    answer: Callable[[httpx.Request], httpx.Response],
) -> None:
    """The error still says which server; the client keeps the address it was given."""
    http = httpx.Client(transport=httpx.MockTransport(answer), base_url="https://host:8443/path")
    client = lakana.Client(url=_URL, token="lakana_pat_k_x", http_client=http)

    with pytest.raises(lakana.LakanaError) as caught:
        client.info()

    assert _SHOWN in str(caught.value)
    assert "s3cret" not in "".join(traceback.format_exception(caught.value))
    assert client.url == _URL


def test_a_repr_shows_the_address_without_the_password() -> None:
    """A client or its configuration in a log or a notebook gives nothing away."""
    shown = repr(ResolvedConfig(url=_URL, token="lakana_pat_k_x")) + repr(
        lakana.Client(url=_URL, token="lakana_pat_k_x", http_client=httpx.Client())
    )

    assert shown.count(_SHOWN) == 2
    assert "s3cret" not in shown


@pytest.mark.parametrize(
    ("url", "mark"),
    [
        ("http://host/x?token=s3cret", "?"),
        ("http://host?", "?"),
        ("http://host/#s3cret", "#"),
        ("http://user:s3cret@host/?a=s3cret#b", "?"),
    ],
)
def test_an_address_with_a_query_is_refused(url: str, mark: str) -> None:
    """Every path would land behind it, so no request could reach the API."""
    with pytest.raises(lakana.ConfigError, match="must end before") as caught:
        lakana.Client(url=url, token="lakana_pat_k_x")

    assert f"`{mark}`" in str(caught.value)
    assert "s3cret" not in str(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://[::1",
        "http://user:s3cret@host:s3cret",
        # Names that only fail when they are looked up.
        f"http://{'s3cret' * 11}.example",
        "http://xn--/s3cret",
        "http://s3cret..example",
    ],
)
def test_an_unreadable_address_is_a_configuration_error(url: str) -> None:
    """The error says what is wrong and how to write it, without httpx's text about the address."""
    with pytest.raises(lakana.ConfigError, match="not a valid URL") as caught:
        lakana.Client(url=url, token="lakana_pat_k_x")

    assert "s3cret" not in "".join(traceback.format_exception(caught.value))
