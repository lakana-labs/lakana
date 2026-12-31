"""FastAPI application construction."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager

from anyio.to_thread import current_default_thread_limiter
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from lakana_core.audit.authorization import flush_suppressed
from lakana_core.audit.content import install_query_text
from lakana_core.audit.denial_limiter import DenialAuditLimiter
from lakana_core.bootstrap import bootstrap_if_needed
from lakana_core.catalog.reserved_names import reserved_names_warning
from lakana_core.ci_oidc.verification import IdTokenVerifier
from lakana_core.config import warn_about_tokens_in_url_paths
from lakana_core.db import create_engine
from lakana_core.deprecation import RemovedSettingError
from lakana_core.grants.admin import ineffective_grants_warning
from lakana_core.grants.break_glass import address_change_warning, holds, record_rp_id
from lakana_core.grants.service import active_instance_admin_ids
from lakana_core.identity.oidc_links import linked_count, unlinked_admin_count
from lakana_core.identity.provider_issuer import (
    issuer_change_warning,
    record_oidc_issuer,
    recorded_issuer,
)
from lakana_core.identity.sessions import utc_now
from lakana_core.oidc.provider import OidcProvider
from lakana_core.one_server import START_LOCK_KEY, one_at_a_time
from lakana_core.readiness import probe_storage, read_database
from lakana_core.removed_settings import removed_settings_problem
from lakana_core.runs.metrics import read_facts
from lakana_core.secrets.crypto import ACCEPT_FORMAT_1_WARNING
from lakana_core.secrets.keys import EnvKeyProvider
from lakana_server import ui
from lakana_server.admission import SPARE_CONNECTIONS, SPARE_THREADS, Admission, AdmissionMiddleware
from lakana_server.api.iceberg.router import router as iceberg_router
from lakana_server.api.platform.access_file import router as access_file_router
from lakana_server.api.platform.artifacts import MANIFEST_DECODE_SLOTS, MAX_CONCURRENT_DOWNLOADS
from lakana_server.api.platform.artifacts import environment_router as artifacts_environment_router
from lakana_server.api.platform.artifacts import router as artifacts_router
from lakana_server.api.platform.audit_events import router as audit_events_router
from lakana_server.api.platform.catalog import router as catalog_router
from lakana_server.api.platform.ci_oidc import router as ci_oidc_router
from lakana_server.api.platform.ci_trust_rules import router as ci_trust_rules_router
from lakana_server.api.platform.cli_sign_in import POLL_RATE
from lakana_server.api.platform.cli_sign_in import open_router as cli_sign_in_open_router
from lakana_server.api.platform.cli_sign_in import router as cli_sign_in_router
from lakana_server.api.platform.column_masks import router as column_masks_router
from lakana_server.api.platform.configuration import router as configuration_router
from lakana_server.api.platform.connections import all_router as connections_all_router
from lakana_server.api.platform.connections import router as connections_router
from lakana_server.api.platform.connections import tests_router as connection_tests_router
from lakana_server.api.platform.deploys import all_deploys_router
from lakana_server.api.platform.deploys import router as deploys_router
from lakana_server.api.platform.environments import router as environments_router
from lakana_server.api.platform.grants import router as grants_router
from lakana_server.api.platform.graph import router as graph_router
from lakana_server.api.platform.groups import router as groups_router
from lakana_server.api.platform.home import router as home_router
from lakana_server.api.platform.info import platform_version
from lakana_server.api.platform.info import router as info_router
from lakana_server.api.platform.interface_state import router as interface_state_router
from lakana_server.api.platform.invites import router as invites_router
from lakana_server.api.platform.jobs import router as jobs_router
from lakana_server.api.platform.models import environment_router as models_environment_router
from lakana_server.api.platform.models import router as models_router
from lakana_server.api.platform.namespaces import router as namespaces_router
from lakana_server.api.platform.oidc_sign_in import open_router as oidc_sign_in_open_router
from lakana_server.api.platform.oidc_sign_in import router as oidc_sign_in_router
from lakana_server.api.platform.package_indexes import router as package_indexes_router
from lakana_server.api.platform.passkeys import router as passkeys_router
from lakana_server.api.platform.pictures import PICTURE_DECODE_SLOTS
from lakana_server.api.platform.pictures import router as pictures_router
from lakana_server.api.platform.principals import router as principals_router
from lakana_server.api.platform.queries import all_router as queries_all_router
from lakana_server.api.platform.queries import router as queries_router
from lakana_server.api.platform.recovery_links import links_router as recovery_links_router
from lakana_server.api.platform.recovery_links import router as recovery_link_router
from lakana_server.api.platform.renames import router as renames_router
from lakana_server.api.platform.repositories import router as repositories_router
from lakana_server.api.platform.repository_probes import router as repository_probes_router
from lakana_server.api.platform.row_filters import router as row_filters_router
from lakana_server.api.platform.runs import all_runs_router, scheduler_router
from lakana_server.api.platform.runs import router as runs_router
from lakana_server.api.platform.saved_queries import (
    environment_router as saved_queries_environment_router,
)
from lakana_server.api.platform.saved_queries import router as saved_queries_router
from lakana_server.api.platform.search import router as search_router
from lakana_server.api.platform.secrets import router as secrets_router
from lakana_server.api.platform.sessions import router as sessions_router
from lakana_server.api.platform.sessions import sign_in_router
from lakana_server.api.platform.sign_in import open_router as passkey_sign_in_router
from lakana_server.api.platform.sign_in import router as sign_in_links_router
from lakana_server.api.platform.sign_in_notices import router as sign_in_notices_router
from lakana_server.api.platform.sign_in_settings import router as sign_in_settings_router
from lakana_server.api.platform.status import router as status_router
from lakana_server.api.platform.tables import dropped_router as dropped_tables_router
from lakana_server.api.platform.tables import (
    environment_dropped_router as environment_dropped_tables_router,
)
from lakana_server.api.platform.tables import expiring_router as expiring_tables_router
from lakana_server.api.platform.tables import router as tables_router
from lakana_server.api.platform.task_connections import router as task_connections_router
from lakana_server.api.platform.task_tokens import router as task_tokens_router
from lakana_server.api.platform.terms import router as terms_router
from lakana_server.api.platform.tokens import all_router as tokens_all_router
from lakana_server.api.platform.tokens import router as tokens_router
from lakana_server.api.platform.usage import router as usage_router
from lakana_server.api.platform.whoami import router as whoami_router
from lakana_server.api.routing import credential_check, describe_openapi
from lakana_server.auth_rate_limit import AuthAuditLimiter
from lakana_server.body_limit import BodyLimitMiddleware, streaming_routes
from lakana_server.browser_guard import BrowserGuard
from lakana_server.client_version import ClientVersionCheck
from lakana_server.concurrency import (
    JSON_PAGES_PER_PRINCIPAL,
    JSON_PAGES_PER_PROCESS,
    OPEN_RESULT_FILES_PER_PRINCIPAL,
    RESULT_FILES_PER_PRINCIPAL,
    RESULT_FILES_PER_PROCESS,
    ThreadSafeConcurrencyLimiter,
    fair_slots,
)
from lakana_server.deprecation import DeprecationHeaders
from lakana_server.errors import install_exception_handlers
from lakana_server.metrics import READ_SECONDS, MetricsReport
from lakana_server.metrics import router as metrics_router
from lakana_server.readiness import ReadinessCheck
from lakana_server.settings import Settings, is_loopback_bind
from lakana_server.sign_in_audit import SignInAuditLimiter
from lakana_server.update_check import update_check_of

logger = logging.getLogger(__name__)

ROUTERS = (
    environments_router,
    namespaces_router,
    renames_router,
    queries_router,
    queries_all_router,
    saved_queries_environment_router,
    saved_queries_router,
    tables_router,
    dropped_tables_router,
    environment_dropped_tables_router,
    expiring_tables_router,
    search_router,
    catalog_router,
    terms_router,
    graph_router,
    artifacts_router,
    artifacts_environment_router,
    models_router,
    models_environment_router,
    iceberg_router,
    principals_router,
    groups_router,
    tokens_router,
    tokens_all_router,
    task_tokens_router,
    grants_router,
    row_filters_router,
    column_masks_router,
    secrets_router,
    connections_router,
    connections_all_router,
    connection_tests_router,
    task_connections_router,
    repositories_router,
    repository_probes_router,
    package_indexes_router,
    deploys_router,
    all_deploys_router,
    runs_router,
    jobs_router,
    scheduler_router,
    all_runs_router,
    audit_events_router,
    usage_router,
    ci_trust_rules_router,
    access_file_router,
    ci_oidc_router,
    whoami_router,
    sign_in_router,
    sign_in_links_router,
    passkey_sign_in_router,
    oidc_sign_in_router,
    oidc_sign_in_open_router,
    cli_sign_in_router,
    cli_sign_in_open_router,
    sign_in_notices_router,
    invites_router,
    recovery_link_router,
    recovery_links_router,
    sessions_router,
    passkeys_router,
    sign_in_settings_router,
    info_router,
    status_router,
    interface_state_router,
    pictures_router,
    home_router,
    configuration_router,
)
"""Every router the application includes, in the order they are included."""


def _record_relying_party(session: Session, rp_id: str) -> None:
    """Record the address passkeys sign in at, and warn when it changed while people are linked.

    The break-glass count (`lakana_core.grants.break_glass`) counts only passkeys of this
    address, and is recounted here after the change rather than trusted from before it.

    Parameters
    ----------
    session
        Database session; committed.
    rp_id
        The host of the public address.
    """
    before = record_rp_id(session, rp_id)
    session.commit()
    warning = address_change_warning(
        before,
        rp_id,
        linked=linked_count(session),
        unlinked_admins=unlinked_admin_count(session),
    )
    if warning is not None:
        logger.warning(warning)


def _record_provider_issuer(session: Session, issuer: str | None) -> None:
    """Record the issuer links count for, and warn when the change stopped some from counting.

    A link to another issuer counts as no link (`lakana_core.identity.provider_issuer`), so the
    people linked to the old one sign in with a passkey again until they link again.

    Parameters
    ----------
    session
        Database session; committed.
    issuer
        `LAKANA_OIDC__ISSUER`; `None` while OIDC sign-in is off.
    """
    change = record_oidc_issuer(session, issuer)
    if change is None:
        return
    warning = issuer_change_warning(
        change,
        linked=linked_count(session),
        unlinked_admins=unlinked_admin_count(session),
        rule_holds=holds(session, active_instance_admin_ids(session)),
    )
    if warning is not None:
        logger.warning(warning)


def _say_the_provider_stays(session: Session) -> None:
    """Log that a server nobody signs in at leaves the recorded identity provider alone.

    Such a server, as beside the workers of a second machine, has no `LAKANA_OIDC__ISSUER` and
    cannot have one. Recording that would turn single sign-on off for the whole instance.

    Parameters
    ----------
    session
        Database session; only read.
    """
    issuer = recorded_issuer(session)
    if isinstance(issuer, str):
        logger.info(
            "This server has no web interface, so the identity provider stays as recorded: %s.",
            issuer,
        )


def _log_startup_warning(
    engine: Engine, warning: Callable[[Session], str | None], unreadable: str
) -> None:
    """Log the start-up warning a check of the stored rows writes, if it writes one.

    Parameters
    ----------
    engine
        The database.
    warning
        Reads the rows and writes the warning, or `None` when there is nothing to say.
    unreadable
        What to log instead when the database fails; start-up goes on.
    """
    try:
        with Session(engine) as session:
            text = warning(session)
    except SQLAlchemyError:
        logger.warning(unreadable, exc_info=True)
    else:
        if text is not None:
            logger.warning(text)


def _say_where_the_interface_is(settings: Settings) -> None:
    """Log the address browsers reach the interface at, with a warning when no one chose it.

    A server that listens beyond this machine and names no public address answers browsers at
    `localhost` only; the REST API answers at every address.

    Parameters
    ----------
    settings
        The server's settings, with the interface on.
    """
    address = settings.public_origin().origin
    if settings.ui.public_url is not None or is_loopback_bind(settings.host):
        logger.info("Browsers reach the web interface at %s.", address)
        return
    logger.warning(
        "Browsers reach the web interface at %s only, because LAKANA_UI__PUBLIC_URL is not set. "
        "Set it to the https:// address people open, or set LAKANA_UI__ENABLED=false to run "
        "without the web interface.",
        address,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the Lakana control-plane application.

    Parameters
    ----------
    settings
        Configuration to build the app with. When `None`, `Settings()` reads
        from the environment (the `LAKANA_` prefix).

    Returns
    -------
    FastAPI
        The application, with its lifespan, routers, and exception handlers
        installed.

    Raises
    ------
    RemovedSettingError
        When `settings` is `None` and the environment sets a setting under a name that is no
        longer read.
    """
    if settings is None:
        removed = removed_settings_problem(os.environ)
        if removed is not None:
            raise RemovedSettingError(removed)
    resolved_settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
        """Build the engine and run lockout-recovery bootstrap on startup.

        Parameters
        ----------
        app
            The application whose `state` this attaches the engine to.

        Yields
        ------
        None
            Control returns to FastAPI for the app's serving lifetime; the
            denial counts not yet recorded are written as summary rows and the
            engine is disposed when the lifespan exits, even if the startup
            bootstrap below raises. Also names, in one WARNING, every
            single-action grant of `MANAGE_GRANT`, `MANAGE_GROUP` or
            `MANAGE_TOKEN`: such a grant has no effect, because those actions
            work only with the `ADMIN` role; and, in another, every table
            name that ends in two underscores and a word, which Lakana keeps for its own
            tables, with the command that renames it (`lakana_core.catalog.reserved_names`).
            A database error while looking for either is logged and start-up goes on.
        """
        warn_about_tokens_in_url_paths(
            logger,
            {
                "LAKANA_RUN__INDEX_URL": resolved_settings.run.index_url,
                "LAKANA_RUN__HTTPS_PROXY": resolved_settings.run.https_proxy,
            },
        )
        if resolved_settings.secrets.accept_format_1:
            logger.warning(ACCEPT_FORMAT_1_WARNING)
        places = resolved_settings.requests.max_concurrent
        engine = create_engine(
            resolved_settings.database,
            lease_seconds=resolved_settings.run.lease_seconds,
            connections=(places, SPARE_CONNECTIONS),
        )
        # Threads for every place and some more (`lakana_server.admission`).
        threads = current_default_thread_limiter()
        threads.total_tokens = max(threads.total_tokens, places + SPARE_THREADS)
        app.state.engine = engine
        app.state.settings = resolved_settings
        # The sign-in services' clock (`deps.get_clock`); a test may replace it.
        app.state.clock = utc_now
        install_query_text(resolved_settings.audit.query_text)
        app.state.auth_audit_limiter = AuthAuditLimiter(
            resolved_settings.audit.sign_in_failures_per_ip_per_minute
        )
        # Its own bucket: a flood of refused exchanges must not hide failed sign-ins.
        app.state.oidc_exchange_audit_limiter = AuthAuditLimiter(
            resolved_settings.audit.sign_in_failures_per_ip_per_minute
        )
        # Its own bucket too: the open passkey sign-in options route, per client address.
        app.state.passkey_options_limiter = AuthAuditLimiter(
            resolved_settings.ui.passkey_options_per_ip_per_minute
        )
        app.state.passkey_options_network_limiter = AuthAuditLimiter(
            resolved_settings.ui.passkey_options_per_network_per_minute
        )
        # And the OIDC sign-in's start, with the same rates, in buckets of its own.
        app.state.oidc_start_limiter = AuthAuditLimiter(
            resolved_settings.ui.passkey_options_per_ip_per_minute
        )
        app.state.oidc_start_network_limiter = AuthAuditLimiter(
            resolved_settings.ui.passkey_options_per_network_per_minute
        )
        # And the command line's sign-in routes (`lakana login`), in buckets of their own.
        app.state.cli_sign_in_limiter = AuthAuditLimiter(
            resolved_settings.ui.passkey_options_per_ip_per_minute
        )
        app.state.cli_sign_in_network_limiter = AuthAuditLimiter(
            resolved_settings.ui.passkey_options_per_network_per_minute
        )
        app.state.cli_poll_limiter = AuthAuditLimiter(
            resolved_settings.ui.passkey_options_per_ip_per_minute * POLL_RATE
        )
        app.state.cli_poll_network_limiter = AuthAuditLimiter(
            resolved_settings.ui.passkey_options_per_network_per_minute * POLL_RATE
        )
        # One verifier per process: it holds the issuers' key cache.
        app.state.ci_oidc_verifier = IdTokenVerifier(resolved_settings.ci_oidc)
        # One provider client per process, for the same reason; `None` while OIDC sign-in is off.
        app.state.oidc_provider = (
            OidcProvider(resolved_settings.oidc) if resolved_settings.oidc.enabled else None
        )
        # And refused reads of the metrics route.
        app.state.metrics_audit_limiter = AuthAuditLimiter(
            resolved_settings.audit.sign_in_failures_per_ip_per_minute
        )
        app.state.sign_in_audit_limiter = SignInAuditLimiter(
            resolved_settings.audit.sign_in_window_minutes * 60.0
        )
        app.state.denial_audit_limiter = DenialAuditLimiter(
            resolved_settings.audit.denials_per_principal_per_minute
        )
        app.state.append_concurrency_limiter = fair_slots(resolved_settings.append.max_concurrent)
        # apart from the appends: a file from a slow line would otherwise keep tables from being
        # written, and it needs a fraction of an append's memory
        app.state.artifact_upload_limiter = fair_slots(resolved_settings.append.max_concurrent)
        app.state.history_concurrency_limiter = fair_slots(
            resolved_settings.append.max_concurrent_history
        )
        app.state.manifest_decode_slots = asyncio.Semaphore(MANIFEST_DECODE_SLOTS)
        app.state.manifest_principals = set()
        app.state.picture_decode_slots = asyncio.Semaphore(PICTURE_DECODE_SLOTS)
        app.state.picture_principals = set()
        app.state.download_slots = fair_slots(MAX_CONCURRENT_DOWNLOADS)
        app.state.json_page_limiter = ThreadSafeConcurrencyLimiter(
            JSON_PAGES_PER_PROCESS, JSON_PAGES_PER_PRINCIPAL
        )
        app.state.result_file_limiter = ThreadSafeConcurrencyLimiter(
            RESULT_FILES_PER_PROCESS, RESULT_FILES_PER_PRINCIPAL
        )
        app.state.open_result_file_limiter = ThreadSafeConcurrencyLimiter(
            None, OPEN_RESULT_FILES_PER_PRINCIPAL
        )
        readiness = resolved_settings.readiness
        app.state.readiness = ReadinessCheck(
            read=functools.partial(
                read_database,
                engine,
                lease_seconds=resolved_settings.run.lease_seconds,
                environments=readiness.environments,
                key_provider=EnvKeyProvider(
                    resolved_settings.secrets.master_key_text(),
                    accept_format_1=resolved_settings.secrets.accept_format_1,
                ),
            ),
            probe=probe_storage,
            timeout_seconds=readiness.timeout_seconds,
            cache_seconds=readiness.cache_seconds,
        )
        app.state.metrics = MetricsReport(
            read=functools.partial(
                read_facts,
                engine,
                lease_seconds=resolved_settings.run.lease_seconds,
                timeout_seconds=READ_SECONDS,
            ),
            readiness=app.state.readiness.failed,
        )
        app.state.update_check = update_check_of(
            resolved_settings.update_check, platform_version(), utc_now
        )
        checking = None

        try:
            # Every step here looks first and writes then, so servers starting together take turns.
            with (
                one_at_a_time(engine, START_LOCK_KEY, "starting"),
                Session(engine) as session,
            ):
                bootstrap_secret = resolved_settings.bootstrap.pat_secret
                token = bootstrap_if_needed(
                    session,
                    resolved_settings.bootstrap.admin,
                    key_id=resolved_settings.bootstrap.pat_key_id,
                    secret=(
                        None if bootstrap_secret is None else bootstrap_secret.get_secret_value()
                    ),
                    token_file=resolved_settings.bootstrap.token_file,
                )
                if resolved_settings.ui.enabled or resolved_settings.ui.public_url is not None:
                    # The issuer first: the relying party's warning counts the people linked to it.
                    _record_provider_issuer(session, resolved_settings.oidc.issuer)
                    _record_relying_party(session, resolved_settings.public_origin().host)
                else:  # nobody signs in here (an issuer needs both), so it decides neither
                    _say_the_provider_stays(session)
            if token is not None:
                configured_key_id = resolved_settings.bootstrap.pat_key_id
                if configured_key_id is not None and (bootstrap_secret is not None):
                    # The caller (e.g. `lakana server start --local`, the Compose bundle)
                    # supplied this credential and already knows the full token. The normal
                    # first start of a local instance, and of a restored Compose instance:
                    # nothing for the reader to act on, so DEBUG.
                    logger.debug(
                        "Created the first administrator %r with the access token whose key "
                        "id %r was supplied at start-up; the token is not logged.",
                        resolved_settings.bootstrap.admin,
                        configured_key_id,
                    )
                else:
                    # The token itself is in the file `bootstrap_if_needed` wrote; it never
                    # reaches a log (#208). The key id is the third `_`-separated part.
                    logger.warning(
                        "Created the first administrator %r. Its access token (key id %s) was "
                        "written to %s; read it there, sign in with it, then delete the file.",
                        resolved_settings.bootstrap.admin,
                        token.split("_", 3)[2],
                        resolved_settings.bootstrap.token_file,
                    )
            _log_startup_warning(
                engine,
                ineffective_grants_warning,
                "The grants that have no effect could not be listed at start-up (a database "
                "error); start-up continues. `lakana grant list` marks them with a note once "
                "the database answers.",
            )
            _log_startup_warning(
                engine,
                reserved_names_warning,
                "The table names that end in two underscores and a word could not be listed at "
                "start-up (a database error); start-up continues. The next start lists them.",
            )
            if app.state.update_check is not None:
                checking = asyncio.create_task(app.state.update_check.run())
            yield
        finally:
            if checking is not None:
                checking.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await checking
            try:
                with Session(engine) as session:
                    flush_suppressed(app.state.denial_audit_limiter, session)
            finally:
                engine.dispose()

    app = FastAPI(lifespan=lifespan)
    install_exception_handlers(app)
    app.state.client_version = ClientVersionCheck(
        platform_version(), [*info_router.routes, *iceberg_router.routes]
    )

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """Report that the process answers HTTP, with no authentication.

        Used by `lakana server start --local` for readiness and by container
        healthchecks. It reveals nothing beyond liveness.

        Returns
        -------
        dict of str to str
            `{"status": "ok"}`.
        """
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> JSONResponse:
        """Report whether the instance can do work, with no authentication.

        Ready means the catalog database answers, every checked environment's storage answers
        (`LAKANA_READINESS__ENVIRONMENTS`), and at least one worker has written a heartbeat
        within `LAKANA_RUN__LEASE_SECONDS`. The answer names the failed checks and nothing
        else, and is reused for `LAKANA_READINESS__CACHE_SECONDS`
        (`lakana_server.readiness`).

        Parameters
        ----------
        request
            The current request, used to reach `app.state.readiness`.

        Returns
        -------
        JSONResponse
            200 `{"status": "ready"}`, or 503 `{"status": "not_ready", "failed": [...]}` with
            `database`, `storage` or `worker`; never cached by a proxy.
        """
        failed = await request.app.state.readiness.failed()
        headers = {"Cache-Control": "no-store"}
        if not failed:
            return JSONResponse({"status": "ready"}, headers=headers)
        return JSONResponse(
            {"status": "not_ready", "failed": list(failed)}, status_code=503, headers=headers
        )

    for router in ROUTERS:
        app.include_router(router)
    if resolved_settings.metrics.token is not None:
        # Without a token there is no route, so the path answers like any unknown one.
        app.include_router(metrics_router)
    if resolved_settings.ui.enabled:
        # `ui.UI_DIST`, read now: the tests point it at a stand-in build.
        ui.mount_ui(app, ui.UI_DIST)
        _say_where_the_interface_is(resolved_settings)
    # Inside the body limit, which reads a JSON body first.
    requests = resolved_settings.requests
    app.add_middleware(
        AdmissionMiddleware,
        admission=Admission(requests.max_concurrent, requests.wait_seconds),
        checks_credential=credential_check(ROUTERS, interface=resolved_settings.ui.enabled),
    )
    app.add_middleware(
        BodyLimitMiddleware,
        max_bytes=resolved_settings.request_body.max_bytes,
        exempt=streaming_routes(ROUTERS),
    )
    app.add_middleware(DeprecationHeaders)
    if resolved_settings.ui.enabled:
        # Outermost: Host and Origin are checked before any route, credential or body.
        app.add_middleware(BrowserGuard, settings=resolved_settings)
    describe_openapi(app, ROUTERS)
    return app
