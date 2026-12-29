"""Entry point for the `lakana-server` console script.

`lakana-server` serves the API with uvicorn; `lakana-server migrate` applies the
metadata database migrations and exits; `lakana-server check-upgrade` lists what stops them.
All read `LAKANA_*` settings.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

import uvicorn

from lakana_core import migrate
from lakana_core.deprecation import (
    SettingNameError,
    log_renamed_settings,
    read_renamed_settings,
)
from lakana_core.errors import ConflictError
from lakana_core.log_setup import configure_logging
from lakana_core.one_server import sole_server
from lakana_core.upgrade_check import (
    UpgradeStoppedError,
    find_old_forms,
    how_to_go_on,
    read_only,
)
from lakana_server.app import create_app
from lakana_server.log_config import uvicorn_log_config
from lakana_server.settings import Settings
from lakana_server.ui import UiNotBuiltError

logger = logging.getLogger(__name__)


def _check_upgrade(url: str) -> int:
    """Print everything that would stop an upgrade of the database, and how to fix it.

    Parameters
    ----------
    url
        SQLAlchemy URL of the metadata database; only read.

    Returns
    -------
    int
        1 when something was found, else 0.
    """
    engine = read_only(url)
    kind = None
    try:
        with engine.connect() as connection:
            age = migrate.schema_age(migrate.current_revision(connection))
            for form in find_old_forms(connection, age):
                if form.kind is not kind:
                    kind = form.kind
                    print(f"{kind.heading}. {kind.fix}")
                print(form.text())
    finally:
        engine.dispose()
    if kind is None:
        print("Nothing in this database stops the upgrade.")
        return 0
    print(how_to_go_on(age))
    return 1


def main(argv: list[str] | None = None) -> None:
    """Serve the API, or run a subcommand.

    Parameters
    ----------
    argv
        Command-line arguments without the program name; `sys.argv[1:]` when
        `None`.

    Raises
    ------
    SystemExit
        With code 1 when `LAKANA_UI__ENABLED` is true and the installation has no usable
        build of the interface, when a setting is set under a name that is no longer read, or
        when one is set under its old and its new name to different values, or when another
        server already uses the SQLite database; the message
        (cause and next steps) goes to stderr alone, without a traceback.

    Notes
    -----
    Logging is set up once the settings are read (`lakana_core.log_setup.configure_logging`):
    `LAKANA_LOG__LEVEL` (INFO by default) and above to stderr with time, level and logger
    name, like the worker, so the INFO lines of `lakana_*` loggers reach
    `docker compose logs server`. Uvicorn keeps its own handlers, with formatters that escape
    control characters like the root handler's (`lakana_server.log_config`), and gets the same
    level, so its access log (one line per request) is printed at INFO and DEBUG only, and not
    at all with `LAKANA_LOG__ACCESS=false`. Forwarded headers (`X-Forwarded-For`,
    `X-Forwarded-Proto`) are believed only from `LAKANA_TRUSTED_PROXIES`, and from no one when
    it is empty, whatever uvicorn's own default or `FORWARDED_ALLOW_IPS` say. A setting set
    under its old name is read under its new one and logged with the code `setting_deprecated`
    (`lakana_core.deprecation`).
    """
    parser = argparse.ArgumentParser(prog="lakana-server", description="Run the Lakana API server.")
    parser.add_argument(
        "command",
        nargs="?",
        choices=["migrate", "check-upgrade"],
        help="migrate: apply migrations; check-upgrade: list what must be fixed before that, "
        "changing nothing",
    )
    args = parser.parse_args(argv)
    try:
        renamed = read_renamed_settings(os.environ)
    except SettingNameError as error:
        print(f"lakana-server: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    settings = Settings()
    configure_logging(settings.log.level)
    log_renamed_settings(logger, renamed)
    if args.command == "migrate":
        try:
            migrate.upgrade(settings.database.url)
        except UpgradeStoppedError as error:
            print(f"lakana-server: {error}", file=sys.stderr)
            raise SystemExit(1) from None
        return
    if args.command == "check-upgrade":
        raise SystemExit(_check_upgrade(settings.database.url))
    try:
        app = create_app(settings)
    except UiNotBuiltError as error:
        print(f"lakana-server: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    try:
        with sole_server(settings.database.url):
            uvicorn.run(
                app,
                host=settings.host,
                port=settings.port,
                log_level=settings.log.level.lower(),
                log_config=uvicorn_log_config(),
                access_log=settings.log.access,
                # Uvicorn would trust `X-Forwarded-*` from 127.0.0.1 (or `FORWARDED_ALLOW_IPS`)
                # unasked.
                proxy_headers=bool(settings.trusted_proxies),
                forwarded_allow_ips=",".join(settings.trusted_proxies),
            )
    except ConflictError as error:
        print(f"lakana-server: {error}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":  # pragma: no cover — exercised only by `python -m lakana_server`
    main()
