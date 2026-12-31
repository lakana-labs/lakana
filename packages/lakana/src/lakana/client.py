"""The SDK's top-level entry point."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Literal, overload

import httpx
import pyarrow as pa

from lakana._ci_oidc import (
    GITLAB_ONE_SUBMISSION,
    choose_audience,
    id_token_for,
    refuse_credentials,
    resolve_provider,
)
from lakana._config import resolve_config
from lakana._http import (
    WHOLE_LIST_PAGE,
    HttpTransport,
    JsonPage,
    every_page,
    json_page,
    server_connection,
    whole_list,
)
from lakana._models import (
    CiToken,
    CiTokenScope,
    ExpiringToken,
    InstanceInfo,
    InstanceStatus,
    QueryStatus,
    SearchHit,
    SearchKindGroup,
    SearchKinds,
    SearchPage,
    StatusDetail,
    TaskTokenScope,
    UpdateCheck,
    Whoami,
    known_fields,
)
from lakana._routes import ROUTES
from lakana._shown_url import without_credentials
from lakana._tokens import mask_token
from lakana.errors import (
    AuthenticationError,
    ConfigError,
    InvalidResponse,
    ValidationError,
    reworded,
)
from lakana.resources.access import Access
from lakana.resources.artifacts import Artifacts
from lakana.resources.audit_events import AuditEvents
from lakana.resources.catalog import Catalog
from lakana.resources.checks import Checks
from lakana.resources.ci_trust_rules import CiTrustRules, exchange_id_token
from lakana.resources.column_masks import ColumnMasks
from lakana.resources.configuration import Configuration
from lakana.resources.connections import Connections
from lakana.resources.deploys import (
    Deployments,
    Deploys,
    OrphanTables,
    ProjectVersions,
    StoredCredentials,
)
from lakana.resources.environments import Environments
from lakana.resources.grants import Grants
from lakana.resources.graph import MetadataGraph
from lakana.resources.groups import Groups
from lakana.resources.jobs import Jobs
from lakana.resources.models import Models
from lakana.resources.namespaces import Namespaces
from lakana.resources.package_indexes import PackageIndexes
from lakana.resources.principals import Principals
from lakana.resources.queries import Queries
from lakana.resources.raw import Raw
from lakana.resources.repositories import Repositories
from lakana.resources.row_filters import RowFilters
from lakana.resources.runs import Runs, Scheduler, Workers, _worker_info
from lakana.resources.saved_queries import SavedQueries
from lakana.resources.secrets import Secrets
from lakana.resources.sign_in import (
    Invites,
    Passkeys,
    RecoveryLinks,
    Sessions,
    SignIn,
    SignInSettingsResource,
)
from lakana.resources.tables import Tables
from lakana.resources.task_connections import TaskConnections
from lakana.resources.task_tokens import TaskTokens
from lakana.resources.terms import Terms
from lakana.resources.tokens import Tokens
from lakana.resources.usage import Usage


def _update_check(body: dict[str, Any] | None) -> UpdateCheck | None:
    """Build what the server knows of a newer release.

    Parameters
    ----------
    body
        The `update` of the status's detail; `None` from an older server.

    Returns
    -------
    UpdateCheck or None
        The same, typed.
    """
    if body is None:
        return None
    checked_at = body["checked_at"]
    return UpdateCheck(
        check=body["check"],
        newer_version=body["newer_version"],
        checked_at=None if checked_at is None else datetime.fromisoformat(checked_at),
    )


class Client:
    """The Lakana SDK's entry point.

    Parameters
    ----------
    url
        The platform API's base URL, given together with `token`. When both are
        omitted, the client reads `LAKANA_URL` and `LAKANA_TOKEN` (set both or
        neither), then the profile in `~/.config/lakana/config.toml`
        (`$XDG_CONFIG_HOME/lakana/config.toml` when that variable is set).
    token
        A PAT or task token.
    profile
        A named profile to select from the profile file, when `url`/`token`
        are not given explicitly and no `LAKANA_URL`/`LAKANA_TOKEN` are set.
    timeout
        Request timeout in seconds.
    verify
        TLS verification setting: `True` (the default), `False`, or a CA
        bundle path.
    http_client
        An existing `httpx.Client` to use instead of building one — for
        example in tests, or Starlette's `TestClient`.
    """

    def __init__(
        self,
        url: str | None = None,
        token: str | None = None,
        *,
        profile: str | None = None,
        timeout: float = 30.0,
        verify: bool | str = True,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._config = resolve_config(url, token, profile)
        self.ci_token: CiToken | None = None
        """The CI token's details when `from_ci_oidc` built this client; never shows the token."""
        self._transport = HttpTransport(
            self._config, timeout=timeout, verify=verify, http_client=http_client
        )
        self.environments = Environments(self._transport)
        self.namespaces = Namespaces(self._transport)
        self.tables = Tables(self._transport)
        self.catalog = Catalog(self._transport)
        self.artifacts = Artifacts(self._transport)
        self.models = Models(self._transport, self.artifacts)
        self.queries = Queries(self._transport)
        self.saved_queries = SavedQueries(self._transport)
        self.principals = Principals(self._transport)
        self.groups = Groups(self._transport)
        self.tokens = Tokens(self._transport)
        self.task_tokens = TaskTokens(self._transport)
        self.configuration = Configuration(self._transport)
        self.sign_in = SignIn(self._transport)
        self.invites = Invites(self._transport)
        self.recovery_links = RecoveryLinks(self._transport)
        self.sessions = Sessions(self._transport)
        self.passkeys = Passkeys(self._transport)
        self.sign_in_settings = SignInSettingsResource(self._transport)
        self.grants = Grants(self._transport)
        self.row_filters = RowFilters(self._transport)
        self.column_masks = ColumnMasks(self._transport)
        self.secrets = Secrets(self._transport)
        self.connections = Connections(self._transport)
        self.task_connections = TaskConnections(self._transport)
        """For the helpers of `lakana.ingest` inside a task: the fetch of a declared connection."""
        self.terms = Terms(self._transport)
        self.raw = Raw(self._transport)
        """The folders and files under `raw/`, to choose an external table's location."""
        self.graph = MetadataGraph(self._transport)
        self.repositories = Repositories(self._transport)
        self.package_indexes = PackageIndexes(self._transport)
        self.ci_trust_rules = CiTrustRules(self._transport)
        self.access = Access(self._transport)
        self.audit_events = AuditEvents(self._transport)
        self.usage = Usage(self._transport)
        self.deploys = Deploys(self._transport)
        self.deployments = Deployments(self._transport)
        self.project_versions = ProjectVersions(self._transport)
        self.orphans = OrphanTables(self._transport)
        self.stored_credentials = StoredCredentials(self._transport)
        """The lines of stored project versions that look like a credential, to mark rotated."""
        self.runs = Runs(self._transport)
        self.jobs = Jobs(self._transport)
        self.checks = Checks(self._transport)
        self.scheduler = Scheduler(self._transport)
        self.workers = Workers(self._transport)

    @classmethod
    def from_ci_oidc(
        cls,
        url: str,
        *,
        environment: str,
        repository: str,
        provider: Literal["github", "gitlab"] | None = None,
        id_token: str | None = None,
        audience: str | None = None,
        timeout: float = 30.0,
        verify: bool | str = True,
        http_client: httpx.Client | None = None,
    ) -> Client:
        """Build a client for a CI job from its OIDC ID token, without a stored secret.

        The job's ID token is exchanged for a CI token (``lakana_ci_…``) that may queue one
        deploy of the job's own commit, or one dry run, of `repository` to `environment`, and
        then follow that run. Each client needs a new exchange: build one per submission. The
        ID token and the CI token stay in memory; neither is written, logged or shown.

        Parameters
        ----------
        url
            The Lakana server's base URL.
        environment
            The environment the job deploys to.
        repository
            The registered repository it deploys.
        provider
            ``github`` asks the GitHub Actions runner for a new ID token (the job needs
            ``permissions: id-token: write``); ``gitlab`` reads ``LAKANA_OIDC_TOKEN``, which the
            job's ``id_tokens:`` entry sets. `None` reads ``LAKANA_OIDC``, and without it takes
            the ID token from ``LAKANA_OIDC_TOKEN``.
        id_token
            The ID token itself; wins over `provider`.
        audience
            The audience to ask GitHub for: the server's ``LAKANA_CI_OIDC__AUDIENCE``. By
            default ``LAKANA_OIDC_AUDIENCE``, and without it `url` exactly as given;
            a `url` with an ``@`` in it, which may belong to a password, is never the default, so
            name the audience then.
        timeout
            Request timeout in seconds.
        verify
            TLS verification for the Lakana server: `True`, `False` or a CA bundle path.
        http_client
            An existing `httpx.Client` to send through, for example in tests.

        Returns
        -------
        Client
            A client authenticated with the CI token; `ci_token` describes it.

        Raises
        ------
        lakana.errors.ConfigError
            If no ID token can be found; the message names the variable or permission to add.
            Also if `url` cannot be used, such as one with a query, or, without `http_client`,
            one with a user or password; and if a `url` with an ``@`` is all that could be the
            audience.
        lakana.errors.AuthenticationError
            If the provider or the server refuses the ID token; the message says why.
        lakana.errors.PermissionDenied
            If no single enabled CI trust rule accepts it for this environment and repository.
        """
        if http_client is None:
            # An address that cannot work is refused before a provider is asked.
            server_connection(url)
            refuse_credentials(url)
        chosen = resolve_provider(provider, os.environ)
        if id_token is not None:
            token = id_token.strip()
            if not token:
                raise ConfigError("id_token is empty: pass the CI job's ID token, or leave it out.")
        else:
            token = id_token_for(
                chosen,
                audience=(
                    choose_audience(audience, url, os.environ) if chosen == "github" else url
                ),
                environ=os.environ,
                timeout=timeout,
                http_client=http_client,
            )
        try:
            issued = exchange_id_token(
                url,
                token,
                environment=environment,
                repository=repository,
                timeout=timeout,
                verify=verify,
                http_client=http_client,
            )
        except AuthenticationError as exc:
            if chosen == "github" or "exchanged before" not in str(exc):
                raise
            refused = reworded(exc, f"{exc}{GITLAB_ONE_SUBMISSION}")
            raise refused from None
        client = cls(
            url=url, token=issued.token, timeout=timeout, verify=verify, http_client=http_client
        )
        client.ci_token = issued
        return client

    @property
    def url(self) -> str:
        """The platform base URL this client talks to.

        Returns
        -------
        str
            The resolved URL.
        """
        return self._config.url

    @overload
    def sql(
        self,
        environment: str,
        sql: str,
        *,
        timeout: float | None = None,
        into: None = None,
        mode: None = None,
        incremental_key: str | None = None,
        evolve_schema: Literal[False] = False,
        break_glass_reason: None = None,
    ) -> pa.Table: ...

    @overload
    def sql(
        self,
        environment: str,
        sql: str,
        *,
        timeout: float | None = None,
        into: str,
        mode: str,
        incremental_key: str | None = None,
        evolve_schema: bool = False,
        break_glass_reason: str | None = None,
    ) -> QueryStatus: ...

    def sql(
        self,
        environment: str,
        sql: str,
        *,
        timeout: float | None = None,
        into: str | None = None,
        mode: str | None = None,
        incremental_key: str | None = None,
        evolve_schema: bool = False,
        break_glass_reason: str | None = None,
    ) -> pa.Table | QueryStatus:
        """Submit a query, wait for it to finish, and return its result or its write status.

        Parameters
        ----------
        environment
            The environment to run the query against.
        sql
            The SQL text to run.
        timeout
            Seconds to wait for the query to finish before giving up, or `None` to wait
            indefinitely.
        into
            Write the result into this table or view instead.
        mode
            `create`, `replace`, `append` or `view`; required with `into`.
        incremental_key
            With `mode="append"`, append only rows past the target's maximum
            of this column.
        evolve_schema
            With `replace`/`append`, let the target adopt the result's schema.
        break_glass_reason
            Write to a protected environment outside a run: 10-500 characters, needs
            `MANAGE_ENVIRONMENT`, audited. The next run of the deployed code may overwrite
            the fix.

        Returns
        -------
        pa.Table or QueryStatus
            The result, or — with `into` — the finished run's status, which
            carries `rows_written`, `snapshot_id`, `watermark` and
            `schema_diff` (a write has no result set).

        Raises
        ------
        lakana.errors.QueryFailed
            If the query fails.
        lakana.errors.ValidationError
            If the write options don't go together, or, before a request, if `environment` has
            whitespace in it and `sql` has none, as when the two changed places.
        TimeoutError
            If `timeout` elapses before the query finishes.
        """
        run = self.queries.submit(
            environment,
            sql,
            into=into,
            mode=mode,
            incremental_key=incremental_key,
            evolve_schema=evolve_schema,
            break_glass_reason=break_glass_reason,
        )
        status = run.wait(timeout=timeout)
        return run.result() if into is None else status

    def whoami(self) -> Whoami:
        """Describe who this client's credential authenticates as.

        Returns
        -------
        Whoami
            The principal's name and type, and its scope if the credential is a task token
            or a CI token.

        Raises
        ------
        lakana.errors.AuthenticationError
            If the credential is invalid, expired or revoked.
        """
        return _whoami_from_json(self._transport.request(ROUTES["whoami"]).json())

    def set_language(self, language: str | None) -> Whoami:
        """Set the language you see catalog texts in, or remove it with `None`.

        Tables and columns then show their labels and descriptions in it where the project or an
        edit has them, unless a call asks for another (`lang=`). A task or CI token may not set
        one.

        Parameters
        ----------
        language
            A language tag such as `"de"` or `"fr-CH"`, any case; `None` removes it.

        Returns
        -------
        Whoami
            Who you are, with the language now stored, in its canonical spelling.

        Raises
        ------
        lakana.errors.PermissionDenied
            For a task or CI token.
        lakana.errors.ValidationError
            If `language` is not a language tag.
        """
        response = self._transport.request(ROUTES["whoami.update"], json={"language": language})
        return _whoami_from_json(response.json())

    def search(
        self,
        environment: str,
        q: str,
        *,
        kind: str | None = None,
        model_kind: str | None = None,
        limit: int = 20,
        offset: int = 0,
        cursor: str | None = None,
        lang: str | None = None,
    ) -> SearchPage:
        """Find tables, columns, labels, descriptions, runs, principals and terms by a text.

        Matching ignores case and finds the text anywhere in a name, label or description. Exact
        matches come first, then names and labels that start with the text, then names and labels
        that contain it, then descriptions and declared grains; within each, tables come before
        columns, runs, principals and terms. Texts in a table's main language always match;
        translated texts match in your language, and each hit's ``language`` says which language
        matched. A table, column or term is one hit, however many of its texts match. You see
        only what you may read: tables and columns with ``READ_TABLE`` on the table, runs with
        ``READ_ENVIRONMENT`` (found by the first four or more characters of the id, the job or the
        repository), principals if you may list them, glossary terms with ``READ_ENVIRONMENT``
        (found by their name, synonyms and definition). A table or column a term links is also
        found by the term's name and synonyms, with ``matched`` ``term`` and the term's key in
        ``term``, if you may read the environment and the table.

        Parameters
        ----------
        environment
            The environment name.
        q
            The text, 1 to 200 characters after trimming.
        kind
            Only this kind of hit: ``table``, ``column``, ``run``, ``principal`` or ``term``
            today. The list is open: a newer server may add kinds, and this method passes any
            value on.
        model_kind
            Only tables whose asset header declares this ``kind``: ``fact``, ``dimension``,
            ``wide``, ``staging`` or ``feature`` today (an open list too); other hits are left
            out.
        limit
            Hits per page, 1 to 1,000.
        offset
            Hits to skip. The hits before them are read again on every call: to go on after a page,
            pass its ``next_cursor`` instead.
        cursor
            A previous page's ``next_cursor``, with the same text and filters; an `offset` then
            counts from there.
        lang
            The language to match translated texts in, such as ``de`` or ``fr-CH``; without it,
            your profile's language, else the instance's main language.

        Returns
        -------
        SearchPage
            The page; ``next_cursor`` asks for the next one.

        Raises
        ------
        lakana.errors.NotFound
            If the environment does not exist.
        lakana.errors.ValidationError
            If the text, ``model_kind``, ``limit`` or ``offset`` is out of range, the message
            naming the range, or ``lang`` is not a language tag.
        """
        if not 1 <= limit <= WHOLE_LIST_PAGE:
            raise ValidationError(f"limit must be between 1 and {WHOLE_LIST_PAGE}; got {limit}.")
        if offset < 0:
            raise ValidationError(f"offset must be 0 or more; got {offset}.")
        params: dict[str, str | int] = {"q": q}
        if kind is not None:
            params["kind"] = kind
        if model_kind is not None:
            params["model_kind"] = model_kind
        if lang is not None:
            params["lang"] = lang
        # The route pages by a cursor: read from the first hit up to the last one asked for.
        hits: list[Any] = []
        following = cursor

        def fetch(after: str | None) -> JsonPage:
            """Read the page that starts at a cursor, no longer than the hits still wanted.

            Parameters
            ----------
            after
                The cursor, or `None` for the first page.

            Returns
            -------
            JsonPage
                The page.
            """
            nonlocal following
            start = cursor if after is None else after
            asked = {**params, "limit": min(offset + limit - len(hits), WHOLE_LIST_PAGE)}
            if start is not None:
                asked["cursor"] = start
            page = json_page(
                self._transport.request(
                    ROUTES["search"], path_params={"env": environment}, params=asked
                ),
                "the search",
            )
            following = page.next_cursor
            return page

        for hit in every_page(fetch):
            hits.append(hit)
            if len(hits) == offset + limit:
                break
        return SearchPage(
            results=[SearchHit(**known_fields(SearchHit, hit)) for hit in hits[offset:]],
            limit=limit,
            offset=offset,
            has_more=following is not None,
            next_cursor=following,
        )

    def search_kinds(
        self, environment: str, q: str, *, per_kind: int = 5, lang: str | None = None
    ) -> SearchKinds:
        """Count the hits of each kind and get the first of each.

        Answers every kind (tables, columns, runs, principals, terms, in that order) with the
        number of hits you may read and the first ``per_kind`` of them, ranked as `search`
        ranks them. Counts stop at 100 (``capped``); to see more of one kind, call `search` with
        that ``kind`` and an ``offset``, which continues where the first hits end. Only what you
        may read is counted. A kind you may not search (runs and terms without
        ``READ_ENVIRONMENT``, principals without the right to list them) has ``searched``
        false.

        Parameters
        ----------
        environment
            The environment name.
        q
            The text, 1 to 200 characters after trimming.
        per_kind
            Hits to get of each kind, 1 to 20.
        lang
            The language to match translated texts in, such as ``de`` or ``fr-CH``; without it,
            your profile's language, else the instance's main language.

        Returns
        -------
        SearchKinds
            The five kinds.

        Raises
        ------
        lakana.errors.NotFound
            If the environment does not exist, or the server is older than this route.
        lakana.errors.ValidationError
            If the text or ``per_kind`` is out of range, the message naming the range, or
            ``lang`` is not a language tag.
        """
        params: dict[str, str | int] = {"q": q, "per_kind": per_kind}
        if lang is not None:
            params["lang"] = lang
        found = whole_list(
            self._transport,
            ROUTES["search.kinds"],
            path_params={"env": environment},
            params=params,
            what="the search",
        )
        return SearchKinds(
            kinds=[
                SearchKindGroup(
                    kind=group["kind"],
                    searched=group["searched"],
                    count=group["count"],
                    capped=group["capped"],
                    results=[SearchHit(**known_fields(SearchHit, hit)) for hit in group["results"]],
                )
                for group in found.items
            ]
        )

    def info(self) -> InstanceInfo:
        """Ask the instance which platform version it runs.

        The request is sent once, without the transport's retries, so a dead server fails fast.

        Returns
        -------
        InstanceInfo
            The instance's version.

        Raises
        ------
        lakana.errors.AuthenticationError
            If the credential is invalid, expired or revoked.
        lakana.errors.NotFound
            If the server predates the endpoint.
        lakana.errors.InvalidResponse
            If the URL answers with something that is not Lakana's JSON.
        """
        response = self._transport.request(ROUTES["info"], retry=False)
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict) or not isinstance(body.get("version"), str):
            raise InvalidResponse(
                f"{without_credentials(self.url)} did not answer like a Lakana server"
            )
        return InstanceInfo(version=body["version"])

    def status(self) -> InstanceStatus:
        """Ask whether the instance is healthy, degraded or down, and why.

        Any signed-in caller may ask. With `MANAGE_ENVIRONMENT` on the instance the answer also
        names every cause and has the detail: busy and total task slots, the workers' memory
        against their limits, the workers, and whether there is a newer release of Lakana, if the
        operator lets the server ask.

        Returns
        -------
        InstanceStatus
            The state, the causes the caller may see, the counts of workers and, for an
            administrator, the detail.

        Raises
        ------
        lakana.errors.AuthenticationError
            If the credential is invalid, expired or revoked.
        lakana.errors.NotFound
            If the server predates the endpoint.
        """
        body = self._transport.request(ROUTES["status"]).json()
        detail = body["detail"]
        return InstanceStatus(
            state=body["state"],
            causes=list(body["causes"]),
            workers_alive=body["workers_alive"],
            workers_total=body["workers_total"],
            detail=None
            if detail is None
            else StatusDetail(
                slots_busy=detail["slots_busy"],
                slots_total=detail["slots_total"],
                memory_used_bytes=detail["memory_used_bytes"],
                memory_limit_bytes=detail["memory_limit_bytes"],
                workers=[_worker_info(item) for item in detail["workers"]],
                update=_update_check(detail.get("update")),
            ),
        )

    def close(self) -> None:
        """Close the underlying HTTP transport."""
        self._transport.close()

    def __enter__(self) -> Client:
        """Return this client for use as a context manager.

        Returns
        -------
        Client
            This client.
        """
        return self

    def __exit__(self, *exc: object) -> None:
        """Close the client on exit from a `with` block.

        Parameters
        ----------
        *exc
            The exception type, value, and traceback, if the block raised
            one. Unused.
        """
        self.close()

    def __repr__(self) -> str:
        """Return a repr with the token masked and the URL without credentials.

        Returns
        -------
        str
            `"Client(url='...', token='lakana_pat_<key>_***')"`, never
            including the token's secret part.
        """
        url = without_credentials(self._config.url)
        return f"Client(url={url!r}, token={mask_token(self._config.token)!r})"


def _whoami_from_json(body: dict[str, Any]) -> Whoami:
    """Read a whoami answer.

    Parameters
    ----------
    body
        The JSON body of `GET` or `PATCH /api/v1/whoami`.

    Returns
    -------
    Whoami
        The caller, as the answer describes it.
    """
    scope = body["task_token"]
    ci = body.get("ci_token")
    return Whoami(
        name=body["name"],
        type=body["type"],
        task_token=None
        if scope is None
        else TaskTokenScope(environment=scope["environment"], asset_scope=scope["asset_scope"]),
        ci_token=None
        if ci is None
        else CiTokenScope(
            rule_id=ci["rule_id"],
            environment=ci["environment"],
            repository=ci["repository"],
            kinds=list(ci["kinds"]),
            sha=ci["sha"],
            expires_at=None
            if ci["expires_at"] is None
            else datetime.fromisoformat(ci["expires_at"]),
            used=bool(ci["used"]),
        ),
        language=body.get("language"),
        token_window_ends_at=(
            datetime.fromisoformat(body["token_window_ends_at"])
            if body.get("token_window_ends_at")
            else None
        ),
        expiring_tokens=tuple(
            ExpiringToken(
                key_id=item["key_id"],
                name=item["name"],
                expires_at=datetime.fromisoformat(item["expires_at"]),
            )
            for item in body.get("expiring_tokens") or ()
        ),
    )
