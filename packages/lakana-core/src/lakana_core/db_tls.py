"""TLS to PostgreSQL, asked for in the database URL as libpq writes it.

``?sslmode=verify-full&sslrootcert=/etc/lakana/db-ca.pem`` makes every connection encrypted and
checks that the database's certificate is signed by that authority and names the host of the
URL. pg8000 takes neither parameter, so `connect_arguments` turns them into its TLS context.
Everything that opens a connection from a URL goes through it: the engine, the migrations and the
check before an upgrade.
"""

from __future__ import annotations

import ssl
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

_DRIVER = "postgresql+pg8000"
_MODE, _ROOTS = "sslmode", "sslrootcert"


def _refuse_lost_parameters(url: str, parsed: URL) -> None:
    """Refuse TLS parameters that stand in the URL and that its parser did not find.

    The driver connects by what the parser found, so the two are compared, and the URL is not
    parsed a second time here: a password with a raw ``?`` or ``@`` moves where the parameters
    begin, and a second reading could disagree about it.

    Parameters
    ----------
    url
        The URL as it was written.
    parsed
        The same, parsed.

    Raises
    ------
    ValueError
        If `sslmode` or `sslrootcert` stands in the database's name, because the ``?`` before the
        parameters is missing, or anywhere else without counting: it has no value, or another
        spelling. The message never holds another part of the URL.
    """
    if f"{_MODE}=" in (parsed.database or ""):
        raise ValueError(
            "LAKANA_DATABASE__URL: sslmode stands in the name of the database. Write a ? "
            "between the name and the parameters: /lakana?sslmode=verify-full."
        )
    values = [
        v for value in parsed.query.values() for v in ([value] if isinstance(value, str) else value)
    ]
    others = [parsed.username, parsed.password, parsed.host, parsed.database, *values]
    written = unquote_plus(url).lower()
    for name in (_MODE, _ROOTS):
        elsewhere = sum(unquote_plus(str(o or "")).lower().count(name) for o in others)
        found = str(parsed.query.get(name, "")).strip()
        if not found and written.count(name) > elsewhere:
            raise ValueError(
                f"LAKANA_DATABASE__URL: {name} has no value or cannot be read, so nothing would "
                "check the database's certificate. Write ?sslmode=verify-full in small letters "
                "after the name of the database, or leave the parameter out. If a variable fills "
                "it in, that variable is empty. In the password, write ? as %3F and @ as %40."
            )


def _tls_parameters(url: URL) -> tuple[bool, Path | None]:
    """Read and check the TLS parameters of a database URL; no file is opened.

    Parameters
    ----------
    url
        The parsed URL.

    Returns
    -------
    tuple of (bool, Path or None)
        Whether the URL asks for TLS, and the file of the authorities it trusts; `None` for those of
        `SSL_CERT_FILE` or, where that is not set, the system's.

    Raises
    ------
    ValueError
        If `sslmode` is not ``verify-full``, or `sslrootcert` is not one absolute path beside
        it. The message never holds another part of the URL.
    """
    mode, roots = url.query.get(_MODE), url.query.get(_ROOTS)
    if mode is None and roots is None:
        return False, None
    if mode != "verify-full":
        raise ValueError(
            "LAKANA_DATABASE__URL: the only sslmode Lakana takes is verify-full, which encrypts "
            "every connection and checks the database's certificate. Write "
            "?sslmode=verify-full, and &sslrootcert=/path/to/ca.pem if a private authority "
            "signed that certificate."
        )
    if roots is None:
        return True, None
    if not isinstance(roots, str) or not Path(roots).is_absolute():
        raise ValueError(
            "LAKANA_DATABASE__URL: sslrootcert must be one absolute path of a PEM file, such as "
            "/etc/lakana/db-ca.pem. Without it the authorities of the file SSL_CERT_FILE names "
            "are trusted or, where that is not set, the system's."
        )
    return True, Path(roots)


def check_url(url: str) -> None:
    """Refuse a database URL whose TLS parameters Lakana cannot follow.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database. What is no URL passes: it fails where it is
        opened, and the parser's own words could quote a part of a password.

    Raises
    ------
    ValueError
        As `_tls_parameters` and `_refuse_lost_parameters` say.
    """
    try:
        parsed = make_url(url)
    except (ArgumentError, ValueError):
        return
    if parsed.drivername == _DRIVER:
        _refuse_lost_parameters(url, parsed)
        _tls_parameters(parsed)


def connect_arguments(url: str) -> tuple[URL, dict[str, Any]]:
    """Split a database URL into what SQLAlchemy takes and the driver's TLS context.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database.

    Returns
    -------
    tuple of (URL, dict)
        The URL without the TLS parameters, and the `connect_args` of `sqlalchemy.create_engine`:
        empty unless the URL asks for TLS. Another driver's URL comes back as it is.

    Raises
    ------
    ValueError
        If the parameters are not ones Lakana takes, or `sslrootcert` names a file that cannot
        be read or holds no certificate; the message names the file.
    """
    parsed = make_url(url)
    if parsed.drivername != _DRIVER:
        return parsed, {}
    _refuse_lost_parameters(url, parsed)
    wanted, roots = _tls_parameters(parsed)
    if not wanted:
        return parsed, {}
    try:
        context = ssl.create_default_context(cafile=None if roots is None else str(roots))
    except OSError as exc:  # an `ssl.SSLError` is one too
        raise ValueError(
            f"LAKANA_DATABASE__URL: sslrootcert names {roots}, which is not a readable PEM file "
            f"with a certificate ({type(exc).__name__})."
        ) from exc
    return parsed.difference_update_query((_MODE, _ROOTS)), {"ssl_context": context}
