"""Unit tests for the SDK's data-plane resources: environments, namespaces, tables, queries."""

from __future__ import annotations

import contextlib
import inspect
import io
import json
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import httpx
import polars as pl
import pyarrow as pa
import pyarrow.ipc
import pytest

from lakana import _usage
from lakana._arrow import (
    _arrow_type_to_json,
    cast_timestamp_ns_columns_to_us,
    json_to_arrow_type,
    schema_to_columns,
)
from lakana._config import ResolvedConfig
from lakana._http import HttpTransport
from lakana._models import (
    AppendResult,
    Column,
    DroppedTable,
    Environment,
    EnvironmentStorage,
    ExternalTable,
    Failure,
    HistoryResult,
    ImpactUse,
    ImpactWarning,
    Lineage,
    LineageEdge,
    LineageNode,
    LoadResult,
    Measure,
    MergeResult,
    ModelReference,
    Namespace,
    PolicyWarning,
    QueryStatus,
    Table,
    TableRebuild,
    TableReference,
    TableReferences,
    TranslationCoverage,
    WaitingFor,
    WriteResult,
)
from lakana._routes import ROUTES, Route
from lakana.client import Client
from lakana.errors import (
    Conflict,
    LakanaConnectionError,
    LakanaError,
    QueryFailed,
    ServerTooOld,
    ValidationError,
)
from lakana.resources.checks import Checks
from lakana.resources.environments import Environments
from lakana.resources.namespaces import Namespaces
from lakana.resources.queries import Queries, QueryRun, _waiting_for_from_json
from lakana.resources.runs import _failure_from_json, _run_from_json
from lakana.resources.tables import (
    Tables,
    _model_from_json,
    _model_reference_from_json,
    _sending_files_read,
    _split_namespace_table,
)

_CONFIG = ResolvedConfig(url="http://api.example", token="lakana_pat_abc_supersecret")


def _transport(handler: Callable[[httpx.Request], httpx.Response]) -> HttpTransport:
    """Build an `HttpTransport` whose own `httpx.Client` uses a mock transport.

    Parameters
    ----------
    handler
        The mock transport's request handler.

    Returns
    -------
    HttpTransport
        A transport backed by `httpx.MockTransport(handler)`.
    """
    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    return HttpTransport(_CONFIG, http_client=client)


# --- Environments ------------------------------------------------------


def test_environments_create_sends_the_right_method_path_and_body() -> None:
    """`environments.create` POSTs the name and storage config."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["json"] = request.read()
        return httpx.Response(
            201,
            json={
                "name": "dev",
                "storage_root": "file:///tmp/dev",
                "storage_secret_ref": None,
                "is_protected": False,
                "properties": {},
            },
        )

    environments = Environments(_transport(handler))
    storage = {"scheme": "file", "root": "file:///tmp/dev", "options": {}}
    result = environments.create("dev", storage)

    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v1/environments"
    assert result == Environment(
        name="dev",
        storage_root="file:///tmp/dev",
        storage_secret_ref=None,
        is_protected=False,
        properties={},
    )


def test_environments_get_sends_a_get_to_the_named_environment() -> None:
    """`environments.get` GETs `/api/v1/environments/{name}`."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        return httpx.Response(
            200,
            json={
                "name": "dev",
                "storage_root": "file:///tmp/dev",
                "storage_secret_ref": "s1",
                "is_protected": True,
                "properties": {"a": "b"},
            },
        )

    environments = Environments(_transport(handler))
    result = environments.get("dev")

    assert seen["method"] == "GET"
    assert seen["path"] == "/api/v1/environments/dev"
    assert result.storage_secret_ref == "s1"
    assert result.is_protected is True


def test_environments_list_parses_every_item() -> None:
    """`environments.list` GETs the collection and parses each item."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/environments"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "name": "dev",
                        "storage_root": "file:///tmp/dev",
                        "storage_secret_ref": None,
                        "is_protected": False,
                        "properties": {},
                    }
                ],
                "next_cursor": None,
            },
        )

    environments = Environments(_transport(handler))
    result = environments.list()

    assert result.items == [
        Environment(
            name="dev",
            storage_root="file:///tmp/dev",
            storage_secret_ref=None,
            is_protected=False,
            properties={},
        )
    ]


_DELETED_ENV = {
    "name": "dev",
    "storage_root": "file:///tmp/dev",
    "storage_secret_ref": None,
    "is_protected": False,
    "properties": {},
    "retention_days": None,
    "deleted_at": "2026-10-20T10:00:00+00:00",
    "purge_after": "2026-10-27T10:00:00+00:00",
}


def test_environments_delete_sends_a_delete() -> None:
    """`environments.delete` DELETEs `/api/v1/environments/{name}`, `purge` as a parameter."""
    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, str(request.url.params)))
        return httpx.Response(204)

    environments = Environments(_transport(handler))
    environments.delete("dev")
    environments.delete("dev", purge=True)

    assert seen == [
        ("DELETE", "/api/v1/environments/dev", ""),
        ("DELETE", "/api/v1/environments/dev", "purge=true"),
    ]


def test_environments_restore_posts_and_list_deleted_asks_for_them() -> None:
    """`restore` POSTs `/restore`; `list(deleted=True)` sends `deleted=true`."""
    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, str(request.url.params)))
        if request.method == "POST":
            return httpx.Response(
                200, json={**_DELETED_ENV, "deleted_at": None, "purge_after": None}
            )
        return httpx.Response(200, json={"items": [_DELETED_ENV], "next_cursor": None})

    environments = Environments(_transport(handler))
    restored = environments.restore("dev")
    (listed,) = environments.list(deleted=True)

    assert seen == [
        ("POST", "/api/v1/environments/dev/restore", ""),
        ("GET", "/api/v1/environments", "deleted=true"),
    ]
    assert (restored.deleted_at, restored.purge_after) == (None, None)
    assert listed.purge_after == datetime(2026, 10, 27, 10, tzinfo=UTC)


def test_environments_purge_rows_posts_and_returns_nothing() -> None:
    """`purge_rows` POSTs `/purge-rows`, with no body, and the 204 answer returns `None`."""
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.read()))
        return httpx.Response(204)

    assert Environments(_transport(handler)).purge_rows("old") is None
    assert seen == [("POST", "/api/v1/environments/old/purge-rows", b"")]


def test_environments_update_storage_sends_a_patch_with_the_given_fields() -> None:
    """`environments.update_storage` PATCHes `/storage` with options/secret_ref."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = request.read()
        return httpx.Response(
            200,
            json={
                "name": "dev",
                "storage_root": "file:///tmp/dev",
                "storage_secret_ref": "new-secret",
                "is_protected": False,
                "properties": {},
            },
        )

    environments = Environments(_transport(handler))
    result = environments.update_storage("dev", options={"k": "v"}, secret_ref="new-secret")

    assert seen["method"] == "PATCH"
    assert seen["path"] == "/api/v1/environments/dev/storage"
    assert b'"options"' in seen["body"]
    assert result.storage_secret_ref == "new-secret"


def test_environments_set_protection_sends_a_patch_with_is_protected() -> None:
    """`environments.set_protection` PATCHes `/api/v1/environments/{name}`."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = request.read()
        return httpx.Response(
            200,
            json={
                "name": "dev",
                "storage_root": "file:///tmp/dev",
                "storage_secret_ref": None,
                "is_protected": True,
                "properties": {},
            },
        )

    environments = Environments(_transport(handler))
    result = environments.set_protection("dev", True)

    assert seen["method"] == "PATCH"
    assert seen["path"] == "/api/v1/environments/dev"
    assert seen["body"] == b'{"is_protected":true}'
    assert result.is_protected is True


# --- Namespaces ----------------------------------------------------------


def test_namespaces_create_sends_the_dotted_path() -> None:
    """`namespaces.create` POSTs the dotted path and properties."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = request.read()
        return httpx.Response(201, json={"path": "gold.sales", "properties": {}})

    namespaces = Namespaces(_transport(handler))
    result = namespaces.create("dev", "gold.sales")

    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v1/environments/dev/namespaces"
    assert seen["body"] == b'{"path":"gold.sales","properties":{}}'
    assert result == Namespace(path="gold.sales", properties={})


def test_namespaces_create_passes_properties_through() -> None:
    """`namespaces.create` includes given properties in the body."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.read() == b'{"path":"gold.sales","properties":{"owner":"alice"}}'
        return httpx.Response(201, json={"path": "gold.sales", "properties": {"owner": "alice"}})

    namespaces = Namespaces(_transport(handler))
    namespaces.create("dev", "gold.sales", properties={"owner": "alice"})


def test_namespaces_get_sends_the_dotted_path_as_a_single_segment() -> None:
    """`namespaces.get` GETs `.../namespaces/{path}` with dots preserved."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        return httpx.Response(200, json={"path": "gold.sales", "properties": {}})

    namespaces = Namespaces(_transport(handler))
    result = namespaces.get("dev", "gold.sales")

    assert seen["path"] == "/api/v1/environments/dev/namespaces/gold.sales"
    assert result.path == "gold.sales"


def test_namespaces_list_parses_every_item() -> None:
    """`namespaces.list` GETs the collection and parses each item."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/environments/dev/namespaces"
        return httpx.Response(
            200, json={"items": [{"path": "gold", "properties": {}}], "next_cursor": None}
        )

    namespaces = Namespaces(_transport(handler))
    result = namespaces.list("dev")

    assert result.items == [Namespace(path="gold", properties={})]


def test_namespaces_delete_sends_a_delete() -> None:
    """`namespaces.delete` DELETEs `.../namespaces/{path}`."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        return httpx.Response(204)

    namespaces = Namespaces(_transport(handler))
    namespaces.delete("dev", "gold.sales")

    assert seen["method"] == "DELETE"
    assert seen["path"] == "/api/v1/environments/dev/namespaces/gold.sales"


# --- Tables: namespace/table splitting -----------------------------------


@pytest.mark.parametrize(
    ("qualified_name", "expected"),
    [
        ("bronze.sales", ("bronze", "sales")),
        ("gold.finance.sales", ("gold.finance", "sales")),
    ],
)
def test_split_namespace_table_splits_on_the_last_dot(
    qualified_name: str, expected: tuple[str, str]
) -> None:
    """The namespace and table split on the final `.`, keeping a dotted namespace intact."""
    assert _split_namespace_table(qualified_name) == expected


def test_split_namespace_table_without_a_dot_is_a_validation_error() -> None:
    """A name with no `.` at all cannot be split into namespace and table."""
    with pytest.raises(ValidationError):
        _split_namespace_table("sales")


# --- Tables: list/get/delete ----------------------------------------------


def test_tables_list_sends_the_namespace_path() -> None:
    """`tables.list` GETs `.../namespaces/{path}/tables`."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/environments/dev/namespaces/gold/tables"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "name": "sales",
                        "namespace": "gold",
                        "uuid": "u1",
                        "metadata_location": "loc1",
                        "schema": [],
                    }
                ],
                "next_cursor": None,
            },
        )

    tables = Tables(_transport(handler))
    result = tables.list("dev", "gold")

    assert result.items == [
        Table(name="sales", namespace="gold", uuid="u1", metadata_location="loc1")
    ]


def test_tables_get_splits_the_qualified_name_into_the_url() -> None:
    """`tables.get` splits `"namespace.table"` across the path and `{name}`."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/environments/dev/namespaces/bronze/tables/sales"
        return httpx.Response(
            200,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": "loc1",
                "schema": [],
            },
        )

    tables = Tables(_transport(handler))
    result = tables.get("dev", "bronze.sales")

    assert result.name == "sales"


def test_tables_get_parses_the_schema_into_columns() -> None:
    """`Table.columns` carries the server's `schema` list."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": "file:///m.json",
                "schema": [{"name": "id", "type": "long", "nullable": False}],
            },
        )

    table = Tables(_transport(handler)).get("dev", "bronze.sales")

    assert table.columns == [Column(name="id", type="long", nullable=False)]


def test_tables_get_carries_the_descriptions() -> None:
    """`Table` and `Column` hold the description and where it came from; older servers send none."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": "file:///m.json",
                "description": "Orders",
                "description_source": "project",
                "schema": [
                    {
                        "name": "id",
                        "type": "long",
                        "nullable": False,
                        "description": "Key",
                        "description_source": "edited",
                    },
                    {"name": "note", "type": "string", "nullable": True},
                ],
            },
        )

    table = Tables(_transport(handler)).get("dev", "bronze.sales")

    assert (table.description, table.description_source) == ("Orders", "project")
    assert [(c.description, c.description_source) for c in table.columns] == [
        ("Key", "edited"),
        (None, None),
    ]


def test_tables_describe_patches_the_table_and_resets_with_none() -> None:
    """`describe` PATCHes `{"description": text}`; `None` is sent as `null`."""
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.content))
        return httpx.Response(
            200,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": None,
                "description": "Orders",
                "description_source": "edited",
                "schema": [],
            },
        )

    tables = Tables(_transport(handler))
    table = tables.describe("dev", "bronze.sales", description="Orders")
    tables.describe("dev", "bronze.sales", description=None)

    assert table.description == "Orders"
    path = "/api/v1/environments/dev/namespaces/bronze/tables/sales"
    assert [(m, p) for m, p, _ in seen] == [("PATCH", path), ("PATCH", path)]
    assert [json.loads(body) for _, _, body in seen] == [
        {"description": "Orders"},
        {"description": None},
    ]


def test_tables_describe_with_a_column_puts_to_the_columns_route() -> None:
    """`describe(..., column=...)` PUTs `.../columns/{column}/description`."""
    seen: list[tuple[str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.content))
        return httpx.Response(
            200,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": None,
                "schema": [],
            },
        )

    Tables(_transport(handler)).describe("dev", "bronze.sales", description="Key", column="id")

    method, path, body = seen[0]
    assert (method, path) == (
        "PUT",
        "/api/v1/environments/dev/namespaces/bronze/tables/sales/columns/id/description",
    )
    assert json.loads(body) == {"description": "Key"}


def test_tables_describe_sends_the_labels_own_language_in_the_body() -> None:
    """`label_language` goes into the body beside `label`; `lang` stays the query parameter."""
    seen: list[tuple[str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method != "GET":
            seen.append((str(request.url.query, "ascii"), json.loads(request.content)))
        return httpx.Response(200, json=_labelled("Sales", "edited", "en"))

    tables = Tables(_transport(handler))
    tables.describe(
        "dev",
        "bronze.sales",
        description="Les ventes.",
        label="Sales",
        lang="fr",
        label_language="en",
    )
    tables.describe("dev", "bronze.sales", label=None, column="id", label_language="de")

    assert seen == [
        ("lang=fr", {"description": "Les ventes.", "label": "Sales", "label_language": "en"}),
        ("", {"label": None, "label_language": "de"}),
    ]


def test_tables_describe_refuses_a_label_language_without_a_label() -> None:
    """Nothing is sent: a label language without a label would change nothing."""
    tables = Tables(_transport(lambda request: httpx.Response(500)))
    with pytest.raises(ValueError, match="label_language names the language of label"):
        tables.describe("dev", "bronze.sales", description="Text", label_language="en")


def _labelled(label: str | None, source: str | None, language: str | None) -> dict[str, Any]:
    """Build a table answer whose own label is `label`, from `source`, in `language`.

    Parameters
    ----------
    label
        The label.
    source
        Where it comes from.
    language
        Its language.

    Returns
    -------
    dict
        The answer's JSON.
    """
    return {
        "name": "sales",
        "namespace": "bronze",
        "uuid": "u1",
        "schema": [],
        "label": label,
        "label_source": source,
        "label_language": language,
        "language": "fr",
        "main_language": "en",
    }


def test_tables_describe_checks_the_label_in_its_language_when_the_answer_shows_another() -> None:
    """The answer is in `lang`; the SDK reads the label back in its own language to confirm it."""
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url.query, "ascii")))
        if request.method == "PATCH":
            return httpx.Response(200, json=_labelled("Ventes", "project", "fr"))
        return httpx.Response(200, json=_labelled("Sales", "edited", "en"))

    table = Tables(_transport(handler)).describe(
        "dev", "bronze.sales", label=" Sales ", lang="fr", label_language="EN"
    )

    assert table.label == "Ventes"
    assert seen == [("PATCH", "lang=fr"), ("GET", "lang=EN")]


def test_tables_describe_trusts_an_answer_that_shows_the_label_in_its_language() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        return httpx.Response(200, json=_labelled("Sales", "edited", "en"))

    Tables(_transport(handler)).describe(
        "dev", "bronze.sales", label="Sales", lang="fr", label_language="en"
    )

    assert seen == ["PATCH"]


def test_tables_describe_says_an_older_server_saved_the_label_in_the_descriptions_language() -> (
    None
):
    """An older server ignores `label_language` and saves the label in `lang`: that is an error."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            return httpx.Response(200, json=_labelled("Sales", "edited", "fr"))
        return httpx.Response(200, json=_labelled("Orders", "project", "en"))

    with pytest.raises(ServerTooOld) as caught:
        Tables(_transport(handler)).describe(
            "dev", "bronze.sales", label="Sales", lang="fr", label_language="en"
        )

    assert str(caught.value) == (
        "The server ignored label_language: it is older than this SDK, so the label was saved in "
        "fr, the description's language, not in en. Upgrade the server to save a label in its own "
        "language; to undo this edit, reset the label with label=None and lang='fr'."
    )


def test_tables_describe_says_an_older_server_reset_the_label_in_the_descriptions_language() -> (
    None
):
    """A reset that leaves the label's edit in `label_language` in place is an error too."""

    def column(label: str | None, source: str | None, language: str | None) -> dict[str, Any]:
        texts = {"label": label, "label_source": source, "label_language": language}
        return {
            **_labelled(None, None, None),
            "schema": [{"name": "id", "type": "long", "nullable": True, **texts}],
        }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            return httpx.Response(200, json=column(None, None, None))
        return httpx.Response(200, json=column("Number", "edited", "en"))

    with pytest.raises(ServerTooOld, match=r"so the label was reset in fr, the description's"):
        Tables(_transport(handler)).describe(
            "dev", "bronze.sales", label=None, column="id", lang="fr", label_language="en"
        )


def test_tables_describe_reads_nothing_back_when_both_languages_are_the_same() -> None:
    """A `label_language` that is `lang` in another case needs no check: one language for both."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.method)
        return httpx.Response(200, json=_labelled("Ventes", "edited", "fr"))

    Tables(_transport(handler)).describe(
        "dev", "bronze.sales", label="Ventes", lang="fr", label_language="FR"
    )

    assert seen == ["PATCH"]


def test_tables_describe_without_lang_names_the_main_language_an_older_server_used() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "PATCH":
            return httpx.Response(200, json=_labelled("Ventes", "edited", "en"))
        return httpx.Response(200, json=_labelled(None, None, None))

    with pytest.raises(ServerTooOld, match=r"saved in en, the table's main language, not in fr"):
        Tables(_transport(handler)).describe(
            "dev", "bronze.sales", label="Ventes", label_language="fr"
        )


def test_tables_delete_sends_a_delete() -> None:
    """`tables.delete` DELETEs `.../namespaces/{path}/tables/{name}`."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        return httpx.Response(204)

    tables = Tables(_transport(handler))
    tables.delete("dev", "bronze.sales")

    assert seen["method"] == "DELETE"
    assert seen["path"] == "/api/v1/environments/dev/namespaces/bronze/tables/sales"


def test_tables_delete_with_purge_sends_it_as_a_query_parameter() -> None:
    """`purge=True` asks for `?purge=true`; without it no parameter is sent."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url.query, "ascii"))
        return httpx.Response(204)

    tables = Tables(_transport(handler))
    tables.delete("dev", "bronze.sales", purge=True)
    tables.delete("dev", "bronze.sales", purge=True, break_glass_reason="incident 1: by hand")

    assert seen == ["purge=true", "purge=true&break_glass_reason=incident+1%3A+by+hand"]


def test_tables_undrop_posts_the_new_name_and_returns_the_table() -> None:
    """`undrop` POSTs `.../tables/{name}/undrop` with `new_name` and the break-glass reason."""
    seen: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(
            200,
            json={
                "name": "sales_before",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": "file:///m.json",
                "schema": [],
            },
        )

    tables = Tables(_transport(handler))
    restored = tables.undrop("dev", "bronze.sales", new_name="sales_before")
    tables.undrop("dev", "bronze.sales")

    assert (restored.name, restored.uuid) == ("sales_before", "u1")
    path = "/api/v1/environments/dev/namespaces/bronze/tables/sales/undrop"
    assert seen == [
        ("POST", path, {"new_name": "sales_before", "break_glass_reason": None}),
        ("POST", path, {"new_name": None, "break_glass_reason": None}),
    ]


def test_tables_rebuild_posts_the_reason_and_returns_the_run() -> None:
    """`rebuild` POSTs `.../tables/{name}/rebuild` with the reason; break-glass is a query."""
    seen: list[tuple[str, str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.method,
                request.url.path,
                str(request.url.query, "ascii"),
                json.loads(request.content),
            )
        )
        return httpx.Response(
            202,
            json={
                "table": "silver.clean",
                "run_id": "r1",
                "repository": "analytics",
                "path": "assets/silver/clean.sql",
            },
        )

    tables = Tables(_transport(handler))
    rebuilt = tables.rebuild("dev", "silver.clean", reason="the source was corrected")
    tables.rebuild(
        "prod", "silver.clean", reason="the source was corrected", break_glass_reason="incident 4"
    )

    assert rebuilt == TableRebuild(
        table="silver.clean",
        run_id="r1",
        repository="analytics",
        path="assets/silver/clean.sql",
    )
    body = {"reason": "the source was corrected"}
    assert seen == [
        ("POST", "/api/v1/environments/dev/namespaces/silver/tables/clean/rebuild", "", body),
        (
            "POST",
            "/api/v1/environments/prod/namespaces/silver/tables/clean/rebuild",
            "break_glass_reason=incident+4",
            body,
        ),
    ]


def test_tables_list_dropped_reads_the_dropped_tables_route() -> None:
    """`list_dropped` GETs `.../namespaces/{path}/dropped-tables` and parses the times."""
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "name": "sales",
                        "namespace": "bronze",
                        "uuid": "u1",
                        "kind": "TABLE",
                        "dropped_at": "2026-10-19T12:00:00Z",
                        "purge_after": "2026-10-26T12:00:00Z",
                        "restorable": True,
                    }
                ],
                "next_cursor": None,
            },
        )

    (dropped,) = Tables(_transport(handler)).list_dropped("dev", namespace="bronze")

    assert seen == ["/api/v1/environments/dev/namespaces/bronze/dropped-tables"]
    assert dropped == DroppedTable(
        name="sales",
        namespace="bronze",
        uuid="u1",
        kind="TABLE",
        dropped_at=datetime.fromisoformat("2026-10-19T12:00:00+00:00"),
        purge_after=datetime.fromisoformat("2026-10-26T12:00:00+00:00"),
        restorable=True,
    )


# --- Tables: create --------------------------------------------------------


def test_tables_create_converts_a_pyarrow_schema() -> None:
    """`tables.create` converts a `pa.Schema` via `schema_to_columns`."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = request.read()
        return httpx.Response(
            201,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": "loc",
                "schema": [],
            },
        )

    tables = Tables(_transport(handler))
    schema = pa.schema([pa.field("id", pa.int64(), nullable=False)])
    result = tables.create("dev", "bronze.sales", schema=schema)

    assert seen["path"] == "/api/v1/environments/dev/namespaces/bronze/tables"
    assert seen["body"] == (
        b'{"name":"sales","schema":[{"name":"id","type":"long","nullable":false}]}'
    )
    assert result.name == "sales"


def test_tables_create_passes_a_json_shaped_schema_through_unmodified() -> None:
    """`tables.create` sends an already-JSON-shaped column list as-is."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.read() == (
            b'{"name":"sales","schema":[{"name":"id","type":"long","nullable":false}]}'
        )
        return httpx.Response(
            201,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": "loc",
                "schema": [],
            },
        )

    tables = Tables(_transport(handler))
    tables.create("dev", "bronze.sales", schema=[{"name": "id", "type": "long", "nullable": False}])


def test_tables_create_external_sends_the_expected_body() -> None:
    """`tables.create_external` POSTs to `.../tables/external`."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/environments/dev/namespaces/raw/tables/external"
        assert request.read() == (
            b'{"name":"landing","location_pattern":"raw/landing/*.parquet","format":"parquet"}'
        )
        return httpx.Response(
            201,
            json={
                "name": "landing",
                "namespace": "raw",
                "location_pattern": "raw/landing/*.parquet",
                "format": "parquet",
                "schema": {"id": "long"},
            },
        )

    tables = Tables(_transport(handler))
    result = tables.create_external("dev", "raw.landing", "raw/landing/*.parquet", "parquet")

    assert result == ExternalTable(
        name="landing",
        namespace="raw",
        location_pattern="raw/landing/*.parquet",
        format="parquet",
        schema={"id": "long"},
    )


# --- Tables: append --------------------------------------------------------


def test_tables_append_sends_the_arrow_stream_content_type_and_body() -> None:
    """`tables.append` sends the exact Arrow-stream Content-Type and a decodable body."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["content_type"] = request.headers["content-type"]
        seen["method"] = request.method
        seen["path"] = request.url.path
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            seen["table"] = reader.read_all()
        return httpx.Response(200, json={"rows": 2, "files": 1, "snapshot_id": "42"})

    tables = Tables(_transport(handler))
    data = pa.table({"id": [1, 2]})
    result = tables.append("dev", "bronze.sales", data)

    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v1/environments/dev/namespaces/bronze/tables/sales/data"
    assert seen["content_type"] == "application/vnd.apache.arrow.stream"
    assert seen["table"].equals(data)
    assert result == AppendResult(rows=2, files=1, snapshot_id="42")


_RECORD = b'{"version":1,"watermark":null}\n'


def _sent(write: str, data: pa.Table, record: bytes | None = None) -> pa.Table:
    """Send `data` with `tables.<write>` and decode the body the server would get.

    Parameters
    ----------
    write
        ``append``, ``replace`` or ``merge``.
    data
        The rows.
    record
        The record of files read the harness sends with it, if any.

    Returns
    -------
    pa.Table
        The decoded body, its schema metadata included.
    """
    seen: dict[str, pa.Table] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            seen["table"] = reader.read_all()
        body = {"rows": 1, "files": 1, "snapshot_id": "1", "rows_inserted": 1, "rows_updated": 0}
        return httpx.Response(200, json=body)

    tables = Tables(_transport(handler))
    keyed = {"key": "id"} if write == "merge" else {}
    with _sending_files_read(record):
        getattr(tables, write)("dev", "bronze.sales", data, **keyed)
    return seen["table"]


@pytest.mark.parametrize("write", ["append", "replace", "merge"])
def test_a_write_sends_the_record_of_files_read_as_schema_metadata(write: str) -> None:
    """The harness's record rides under ``lakana.files-read``, unchanged; the rows do not change."""
    data = pa.table({"id": [1]})
    sent = _sent(write, data, _RECORD)
    assert sent.schema.metadata == {b"lakana.files-read": _RECORD}
    assert sent.replace_schema_metadata(None).equals(data)


def test_a_history_or_a_load_never_carries_a_record() -> None:
    """Only an append, a replace or a merge records the files read; the server refuses others."""
    bodies: list[pa.Table] = []

    def handler(request: httpx.Request) -> httpx.Response:
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            bodies.append(reader.read_all())
        return httpx.Response(200, json={})

    tables = Tables(_transport(handler))
    with _sending_files_read(_RECORD), contextlib.suppress(Exception):
        tables.history("dev", "bronze.sales", pa.table({"id": [1]}), key="id")
    assert bodies[0].schema.metadata is None


def test_the_record_is_not_in_the_public_signatures() -> None:
    """The harness sends it through `_sending_files_read`; nobody passes one by accident."""
    for write in (Tables.append, Tables.replace, Tables.merge):
        assert "files_read" not in inspect.signature(write).parameters


@pytest.mark.parametrize("write", ["append", "replace", "merge"])
def test_a_write_without_a_record_drops_a_stray_key(write: str) -> None:
    """A caller's table that carries the key by accident sends no record; its other keys stay."""
    data = pa.table({"id": [1]}).replace_schema_metadata(
        {b"lakana.files-read": _RECORD, b"lakana.files_read": _RECORD, b"other": b"kept"}
    )
    assert _sent(write, data).schema.metadata == {b"other": b"kept"}
    assert _sent(write, pa.table({"id": [1]})).schema.metadata is None


def test_tables_append_accepts_a_record_batch() -> None:
    """`tables.append` accepts a bare `pa.RecordBatch`, not just a `pa.Table`."""
    batch = pa.record_batch({"id": [1]})

    def handler(request: httpx.Request) -> httpx.Response:
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            assert reader.read_all().equals(pa.Table.from_batches([batch]))
        return httpx.Response(200, json={"rows": 1, "files": 1, "snapshot_id": "1"})

    tables = Tables(_transport(handler))
    tables.append("dev", "bronze.sales", batch)


def test_tables_append_accepts_anything_pa_table_accepts() -> None:
    """`tables.append` accepts a plain dict of columns, coerced via `pa.table()`."""

    def handler(request: httpx.Request) -> httpx.Response:
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            assert reader.read_all().column("id").to_pylist() == [1, 2]
        return httpx.Response(200, json={"rows": 2, "files": 1, "snapshot_id": "1"})

    tables = Tables(_transport(handler))
    tables.append("dev", "bronze.sales", {"id": [1, 2]})


def test_tables_append_retries_exactly_once_on_conflict() -> None:
    """A single `Conflict` is retried once, and the retry's success is returned."""
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(409, json={"detail": "conflict"})
        return httpx.Response(200, json={"rows": 1, "files": 1, "snapshot_id": "7"})

    tables = Tables(_transport(handler))
    result = tables.append("dev", "bronze.sales", pa.table({"id": [1]}))

    assert attempts["n"] == 2
    assert result.snapshot_id == "7"


def test_tables_append_raises_conflict_if_the_retry_also_conflicts() -> None:
    """A second consecutive `Conflict` is not retried again — it propagates."""
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        return httpx.Response(409, json={"detail": "conflict"})

    tables = Tables(_transport(handler))
    with pytest.raises(Conflict):
        tables.append("dev", "bronze.sales", pa.table({"id": [1]}))

    assert attempts["n"] == 2


def test_tables_append_sends_batches_of_at_most_65536_rows() -> None:
    """A table larger than one batch is split so no IPC message exceeds 65,536 rows.

    The server bounds cumulative batches-times-
    columns; capping rows-per-batch on the SDK side keeps a normal, even
    very large, single-column upload's batch count (and thus its
    contribution to that cap) far below what would ever be a problem,
    without the caller needing to think about chunking at all.
    """
    seen_batch_sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            for batch in reader:
                seen_batch_sizes.append(batch.num_rows)
        return httpx.Response(200, json={"rows": 200_000, "files": 1, "snapshot_id": "1"})

    tables = Tables(_transport(handler))
    data = pa.table({"id": list(range(200_000))})

    tables.append("dev", "bronze.sales", data)

    assert seen_batch_sizes, "no batches were sent"
    assert all(size <= 65_536 for size in seen_batch_sizes)
    assert sum(seen_batch_sizes) == 200_000


def test_tables_append_sends_a_single_chunk_worth_of_data_when_small() -> None:
    """A table well under the batch-row bound is still sent as exactly one batch."""
    seen_batch_sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            for batch in reader:
                seen_batch_sizes.append(batch.num_rows)
        return httpx.Response(200, json={"rows": 3, "files": 1, "snapshot_id": "1"})

    tables = Tables(_transport(handler))
    tables.append("dev", "bronze.sales", pa.table({"id": [1, 2, 3]}))

    assert seen_batch_sizes == [3]


def test_tables_append_uses_its_own_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """`tables.append` sends its own 300s timeout, not the transport's general default."""
    seen_timeouts: list[float | None] = []
    real_request = HttpTransport.request

    def spying_request(
        self: HttpTransport,
        route: Route,
        *,
        path_params: Mapping[str, str] | None = None,
        params: Mapping[str, object] | None = None,
        json: object | None = None,
        content: bytes | Iterator[bytes] | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> httpx.Response:
        seen_timeouts.append(timeout)
        return real_request(
            self,
            route,
            path_params=path_params,
            params=params,
            json=json,
            content=content,
            headers=headers,
            timeout=timeout,
        )

    monkeypatch.setattr(HttpTransport, "request", spying_request)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"rows": 1, "files": 1, "snapshot_id": "1"})

    tables = Tables(_transport(handler))
    tables.append("dev", "bronze.sales", pa.table({"id": [1]}))

    assert seen_timeouts == [300.0]


def test_tables_replace_puts_the_arrow_stream_with_its_options() -> None:
    """`tables.replace` PUTs the stream, with `evolve_schema` and one `source` per source."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["params"] = request.url.params.multi_items()
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            seen["table"] = reader.read_all()
        return httpx.Response(
            200,
            json={
                "rows": 2,
                "files": 1,
                "snapshot_id": "9",
                "schema_diff": {"added": [{"name": "n", "type": "long"}]},
            },
        )

    data = pa.table({"id": [1, 2]})
    result = Tables(_transport(handler)).replace(
        "dev", "gold.daily", data, evolve_schema=True, sources=["bronze.a", "bronze.b"]
    )

    assert seen["method"] == "PUT"
    assert seen["path"] == "/api/v1/environments/dev/namespaces/gold/tables/daily/data"
    assert seen["params"] == [
        ("evolve_schema", "true"),
        ("source", "bronze.a"),
        ("source", "bronze.b"),
    ]
    assert seen["table"].equals(data)
    assert result == WriteResult(
        rows=2, files=1, snapshot_id="9", schema_diff={"added": [{"name": "n", "type": "long"}]}
    )


def test_tables_replace_retries_exactly_once_on_conflict() -> None:
    """A `Conflict` proves nothing committed, so one retry is safe, as for `append`."""
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(409, json={"detail": "conflict"})
        return httpx.Response(200, json={"rows": 1, "files": 1, "snapshot_id": "3"})

    result = Tables(_transport(handler)).replace("dev", "gold.daily", pa.table({"id": [1]}))

    assert attempts["n"] == 2
    assert result.snapshot_id == "3"
    assert result.schema_diff is None


_UPLOADS = "/api/v1/environments/dev/namespaces/gold/tables/daily/uploads"


def _upload_server(
    limit: int, seen: list[tuple[str, str, Any]], *, lose: str | None = None
) -> Callable[[httpx.Request], httpx.Response]:
    """Answer the upload routes as the server does, recording each request.

    Parameters
    ----------
    limit
        The `part_max_bytes` the server announces.
    seen
        Each request's method, path and body (the decoded rows of a part, the JSON of a begin),
        appended in order.
    lose
        The method and path of a request whose first answer is lost (a dropped connection).

    Returns
    -------
    Callable
        The handler.
    """
    lost: set[str] = set()

    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.method} {request.url.path}"
        body: Any = None
        if request.method == "PUT":
            with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
                body = reader.read_all()
        elif request.content:
            body = json.loads(request.content)
        seen.append((request.method, request.url.path, body))
        if key == lose and key not in lost:
            lost.add(key)
            raise httpx.ReadError("connection reset")
        if request.url.path == _UPLOADS:
            return httpx.Response(
                201,
                json={"upload_id": "u1", "part_max_bytes": limit, "expires_at": None},
            )
        if request.method == "PUT":
            return httpx.Response(200, json={"parts": 1, "rows": body.num_rows})
        if request.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"rows": 3, "files": 1, "snapshot_id": "5"})

    return handler


def test_begin_upload_sends_the_write_and_its_options() -> None:
    seen: list[tuple[str, str, Any]] = []
    upload = Tables(_transport(_upload_server(1 << 20, seen))).begin_upload(
        "dev",
        "gold.daily",
        write="append",
        evolve_schema=True,
        sources=["bronze.a"],
        source_versions={"models.m": 3},
        break_glass_reason="incident 42: by hand",
        expected_snapshot_id=7,
    )
    assert (upload.id, upload.part_max_bytes, upload.expires_at) == ("u1", 1 << 20, None)
    assert seen == [
        (
            "POST",
            _UPLOADS,
            {
                "write": "append",
                "evolve_schema": True,
                "sources": ["bronze.a"],
                "source_versions": {"models.m": 3},
                "break_glass_reason": "incident 42: by hand",
                "expected_snapshot_id": "7",
            },
        )
    ]


def test_the_sdk_splits_a_part_over_part_max_bytes() -> None:
    seen: list[tuple[str, str, Any]] = []
    upload = Tables(_transport(_upload_server(4096, seen))).begin_upload("dev", "gold.daily")
    upload.add(pa.table({"id": pa.array(range(2000), pa.int64())}))
    upload.add(pl.DataFrame({"id": [9]}))
    parts = [(path, body) for method, path, body in seen if method == "PUT"]
    assert len(parts) > 3
    assert [path.rsplit("/", 1)[1] for path, _ in parts] == [str(n) for n in range(len(parts))]
    ids = [i for _, body in parts for i in body.column("id").to_pylist()]
    assert ids == [*range(2000), 9]


def test_a_single_row_over_part_max_bytes_is_sent_for_the_server_to_refuse() -> None:
    seen: list[tuple[str, str, Any]] = []
    upload = Tables(_transport(_upload_server(16, seen))).begin_upload("dev", "gold.daily")
    upload.add(pa.table({"id": [1]}))
    assert [method for method, _, _ in seen] == ["POST", "PUT"]


def test_a_part_is_resent_once_after_a_lost_answer(waits: list[float]) -> None:
    seen: list[tuple[str, str, Any]] = []
    handler = _upload_server(1 << 20, seen, lose=f"PUT {_UPLOADS}/u1/parts/0")
    upload = Tables(_transport(handler)).begin_upload("dev", "gold.daily")
    upload.add(pa.table({"id": [1]}))
    upload.add(pa.table({"id": [2]}))
    assert [path.rsplit("/", 1)[1] for method, path, _ in seen if method == "PUT"] == [
        "0",
        "0",
        "1",
    ]


def test_commit_is_resent_once_after_a_lost_answer(waits: list[float]) -> None:
    seen: list[tuple[str, str, Any]] = []
    handler = _upload_server(1 << 20, seen, lose=f"POST {_UPLOADS}/u1/commit")
    upload = Tables(_transport(handler)).begin_upload("dev", "gold.daily")
    upload.add(pa.table({"id": [1]}))
    result = upload.commit()
    assert result == WriteResult(rows=3, files=1, snapshot_id="5", schema_diff=None)
    assert [method for method, path, _ in seen if path.endswith("/commit")] == ["POST", "POST"]


@pytest.fixture
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the SDK's waits instead of waiting.

    Parameters
    ----------
    monkeypatch
        The fixture.

    Returns
    -------
    list of float
        Each wait's seconds, in order.
    """
    seen: list[float] = []
    monkeypatch.setattr("lakana.resources.tables._sleep", seen.append)
    return seen


_RUNNING = (
    "The commit of upload u1 has started already and is still writing gold.daily; send the "
    "commit again once it has finished to get its result."
)


def _commit_server(answers: list[httpx.Response]) -> Callable[[httpx.Request], httpx.Response]:
    """Begin an upload, then answer each commit with the next of `answers`.

    Parameters
    ----------
    answers
        The commit's answers, in order; consumed.

    Returns
    -------
    Callable
        The handler.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == _UPLOADS:
            return httpx.Response(
                201, json={"upload_id": "u1", "part_max_bytes": 1 << 20, "expires_at": None}
            )
        return answers.pop(0)

    return handler


def test_a_resent_commit_waits_for_the_first_to_finish(waits: list[float]) -> None:
    """A proxy's 504 on a long commit: wait, send again, and ask until the first has landed."""
    answers = [
        httpx.Response(504, json={"detail": "gateway timeout"}),
        httpx.Response(409, json={"detail": _RUNNING, "code": "upload_commit_running"}),
        httpx.Response(409, json={"detail": _RUNNING, "code": "upload_commit_running"}),
        httpx.Response(200, json={"rows": 3, "files": 1, "snapshot_id": "5"}),
    ]
    upload = Tables(_transport(_commit_server(answers))).begin_upload("dev", "gold.daily")
    assert upload.commit().snapshot_id == "5"
    assert waits == [2.0, 5.0, 5.0]


def test_a_resend_honours_retry_after(waits: list[float]) -> None:
    answers = [
        httpx.Response(503, json={"detail": "busy"}, headers={"Retry-After": "1"}),
        httpx.Response(200, json={"rows": 3, "files": 1, "snapshot_id": "5"}),
    ]
    upload = Tables(_transport(_commit_server(answers))).begin_upload("dev", "gold.daily")
    upload.commit()
    assert waits == [1.0]


def test_a_commit_still_running_at_the_deadline_raises_its_conflict(waits: list[float]) -> None:
    answers = [
        httpx.Response(502, json={"detail": "bad gateway"}, headers={"Retry-After": "soon"}),
        httpx.Response(409, json={"detail": _RUNNING, "code": "upload_commit_running"}),
    ]
    upload = Tables(_transport(_commit_server(answers))).begin_upload("dev", "gold.daily")
    with pytest.raises(Conflict, match="is still writing"):
        upload.commit(timeout=3.0)
    assert waits == [2.0]


def test_a_commit_already_running_on_the_first_send_is_not_waited_for(
    waits: list[float],
) -> None:
    """Without a lost answer of this call, the running commit is someone else's: say so."""
    answers = [httpx.Response(409, json={"detail": _RUNNING, "code": "upload_commit_running"})]
    upload = Tables(_transport(_commit_server(answers))).begin_upload("dev", "gold.daily")
    with pytest.raises(Conflict, match="is still writing"):
        upload.commit()
    assert waits == []


def test_an_interrupted_commit_is_not_waited_for(waits: list[float]) -> None:
    """`UploadOutcomeUnknown` never resolves: the SDK raises it at once, it does not poll."""
    unknown = (
        "The commit of upload u1 was interrupted, and whether it wrote gold.daily is not known."
    )
    answers = [
        httpx.Response(504, json={"detail": "gateway timeout"}),
        httpx.Response(409, json={"detail": unknown, "code": "upload_outcome_unknown"}),
    ]
    upload = Tables(_transport(_commit_server(answers))).begin_upload("dev", "gold.daily")
    with pytest.raises(Conflict, match="was interrupted") as caught:
        upload.commit()
    assert caught.value.code == "upload_outcome_unknown"
    assert waits == [2.0]


def test_another_conflict_after_a_resend_is_raised(waits: list[float]) -> None:
    answers = [
        httpx.Response(504, json={"detail": "gateway timeout"}),
        httpx.Response(409, json={"detail": "gold.daily changed during the write; retry."}),
    ]
    upload = Tables(_transport(_commit_server(answers))).begin_upload("dev", "gold.daily")
    with pytest.raises(Conflict, match="changed during the write"):
        upload.commit()


def test_a_refusal_is_not_resent() -> None:
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.method)
        if request.method == "POST" and request.url.path == _UPLOADS:
            return httpx.Response(
                201, json={"upload_id": "u1", "part_max_bytes": 1 << 20, "expires_at": None}
            )
        return httpx.Response(422, json={"detail": "other columns"})

    upload = Tables(_transport(handler)).begin_upload("dev", "gold.daily")
    with pytest.raises(ValidationError, match="other columns"):
        upload.add(pa.table({"id": [1]}))
    assert attempts == ["POST", "PUT"]


def test_leaving_the_block_with_an_error_aborts() -> None:
    seen: list[tuple[str, str, Any]] = []
    tables = Tables(_transport(_upload_server(1 << 20, seen)))
    with pytest.raises(RuntimeError), tables.begin_upload("dev", "gold.daily") as upload:
        upload.add(pa.table({"id": [1]}))
        raise RuntimeError("the model failed")
    assert seen[-1][:2] == ("DELETE", f"{_UPLOADS}/u1")


def test_a_failed_abort_does_not_hide_the_first_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            raise httpx.ConnectError("down")
        return httpx.Response(
            201, json={"upload_id": "u1", "part_max_bytes": 1, "expires_at": "2026-12-05T13:00:00Z"}
        )

    with (
        pytest.raises(RuntimeError, match="first"),
        Tables(_transport(handler)).begin_upload("dev", "gold.daily"),
    ):
        raise RuntimeError("first")


def test_leaving_the_block_after_the_commit_or_without_an_error_aborts_nothing() -> None:
    seen: list[tuple[str, str, Any]] = []
    tables = Tables(_transport(_upload_server(1 << 20, seen)))
    with tables.begin_upload("dev", "gold.daily") as upload:
        upload.add(pa.table({"id": [1]}))
    with pytest.raises(RuntimeError), tables.begin_upload("dev", "gold.daily") as upload:
        upload.add(pa.table({"id": [1]}))
        upload.commit()
        raise RuntimeError("after the commit")
    assert "DELETE" not in [method for method, _, _ in seen]


def test_tables_append_sends_one_source_parameter_per_source() -> None:
    """`sources=` becomes a repeated `source` query parameter; none when omitted."""
    seen: list[list[tuple[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.multi_items())
        return httpx.Response(200, json={"rows": 1, "files": 1, "snapshot_id": "1"})

    tables = Tables(_transport(handler))
    tables.append("dev", "gold.daily", pa.table({"id": [1]}), sources=["bronze.a"])
    tables.append("dev", "gold.daily", pa.table({"id": [1]}))

    assert seen == [[("source", "bronze.a")], []]


def test_replace_and_append_send_source_versions_sorted() -> None:
    """`source_versions=` becomes a repeated `source_version` parameter, sorted by name."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"rows": 1, "files": 1, "snapshot_id": "1"})

    tables = Tables(_transport(handler))
    data = pa.table({"id": [1]})
    tables.replace(
        "dev",
        "gold.scores",
        data,
        sources=["models.b", "models.a"],
        source_versions={"models.b": 2, "models.a": 7},
    )
    tables.append("dev", "gold.scores", data, source_versions={"models.a": 1})
    tables.append("dev", "gold.scores", data, source_versions={})
    assert seen[0].url.params.get_list("source_version") == ["7:models.a", "2:models.b"]
    assert seen[1].url.params.get_list("source_version") == ["1:models.a"]
    assert "source_version" not in seen[2].url.params


# --- Tables: merge ---------------------------------------------------------


def test_tables_merge_posts_the_stream_with_the_key_repeated() -> None:
    """`tables.merge` POSTs to `…/merge` with one `key` per column and returns the counts."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["params"] = request.url.params.multi_items()
        seen["content_type"] = request.headers["content-type"]
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            seen["table"] = reader.read_all()
        return httpx.Response(
            200, json={"snapshot_id": "11", "rows_inserted": 3, "rows_updated": 2}
        )

    data = pa.table({"id": [1, 2], "region": ["eu", "us"]})
    result = Tables(_transport(handler)).merge(
        "dev",
        "silver.customers",
        data,
        key=["id", "region"],
        sources=["bronze.raw"],
        source_versions={"models.a": 4},
        break_glass_reason="incident 4: fix two customers",
        expected_snapshot_id=10,
    )

    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v1/environments/dev/namespaces/silver/tables/customers/merge"
    assert seen["content_type"] == "application/vnd.apache.arrow.stream"
    assert seen["params"] == [
        ("key", "id"),
        ("key", "region"),
        ("source", "bronze.raw"),
        ("source_version", "4:models.a"),
        ("break_glass_reason", "incident 4: fix two customers"),
        ("expected_snapshot_id", "10"),
    ]
    assert seen["table"].equals(data)
    assert result == MergeResult(snapshot_id="11", rows_inserted=3, rows_updated=2)


def test_tables_merge_accepts_a_single_key_as_a_string() -> None:
    """`key="id"` is one column, not the letters `i` and `d`."""
    seen: list[list[str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.get_list("key"))
        return httpx.Response(200, json={"snapshot_id": "1", "rows_inserted": 1, "rows_updated": 0})

    Tables(_transport(handler)).merge("dev", "silver.customers", pa.table({"id": [1]}), key="id")

    assert seen == [["id"]]


def test_tables_merge_refuses_an_empty_key_before_sending() -> None:
    """No request goes out without a key column."""
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={})

    with pytest.raises(ValueError, match="at least one key column"):
        Tables(_transport(handler)).merge("dev", "silver.customers", pa.table({"id": [1]}), key=[])

    assert sent == []


def test_tables_merge_raises_conflict_without_a_retry_when_a_snapshot_is_expected() -> None:
    """With `expected_snapshot_id` the conflict is the answer: one request, `Conflict`."""
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        return httpx.Response(409, json={"detail": "silver.customers changed; retry."})

    with pytest.raises(Conflict):
        Tables(_transport(handler)).merge(
            "dev", "silver.customers", pa.table({"id": [1]}), key=["id"], expected_snapshot_id=7
        )

    assert attempts["n"] == 1


def test_tables_merge_retries_once_on_conflict_without_an_expected_snapshot() -> None:
    """Without a precondition a conflict proves nothing committed: one retry, as `append`."""
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(409, json={"detail": "conflict"})
        return httpx.Response(200, json={"snapshot_id": "5", "rows_inserted": 0, "rows_updated": 1})

    result = Tables(_transport(handler)).merge(
        "dev", "silver.customers", pa.table({"id": [1]}), key=["id"]
    )

    assert attempts["n"] == 2
    assert result.rows_updated == 1


# --- Tables: history -------------------------------------------------------


def test_tables_history_posts_the_stream_with_its_parameters() -> None:
    """The key, `valid_from`, `close_missing` and the sources travel as query parameters."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = request.url.params.multi_items()
        return httpx.Response(
            200,
            json={
                "snapshot_id": "11",
                "versions_opened": 2,
                "versions_closed": 1,
                "closed_missing": 0,
                "created": False,
                "versions_filled": 3,
                "columns_added": ["segment"],
            },
        )

    result = Tables(_transport(handler)).history(
        "dev",
        "gold.dim_customer",
        pa.table({"customer_id": ["A"], "changed_at": [datetime(2026, 1, 1, tzinfo=UTC)]}),
        key=["customer_id"],
        valid_from="changed_at",
        close_missing=True,
        sources=["silver.customers"],
    )

    assert seen["path"] == "/api/v1/environments/dev/namespaces/gold/tables/dim_customer/history"
    assert seen["params"] == [
        ("key", "customer_id"),
        ("valid_from", "changed_at"),
        ("close_missing", "true"),
        ("source", "silver.customers"),
    ]
    assert result == HistoryResult(
        snapshot_id="11",
        versions_opened=2,
        versions_closed=1,
        closed_missing=0,
        created=False,
        versions_filled=3,
        columns_added=("segment",),
    )


def test_tables_history_refuses_an_empty_key_and_retries_a_conflict_once() -> None:
    """An empty key is refused before sending; a conflict without a precondition is retried."""
    with pytest.raises(ValueError, match="at least one key column"):
        Tables(_transport(lambda r: httpx.Response(200, json={}))).history(
            "dev", "gold.dim_customer", pa.table({"customer_id": ["A"]}), key=[]
        )
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return httpx.Response(409, json={"detail": "conflict"})
        return httpx.Response(
            200,
            json={
                "snapshot_id": None,
                "versions_opened": 0,
                "versions_closed": 0,
                "closed_missing": 0,
                "created": False,
            },
        )

    Tables(_transport(handler)).history(
        "dev", "gold.dim_customer", pa.table({"customer_id": ["A"]}), key="customer_id"
    )
    assert attempts["n"] == 2


# --- lakana._arrow: schema_to_columns ----------------------------------------


@pytest.mark.parametrize(
    ("arrow_type", "expected"),
    [
        (pa.int32(), "int"),
        (pa.int64(), "long"),
        (pa.float32(), "float"),
        (pa.float64(), "double"),
        (pa.bool_(), "boolean"),
        (pa.string(), "string"),
        (pa.large_string(), "string"),
        (pa.binary(), "binary"),
        (pa.large_binary(), "binary"),
        (pa.date32(), "date"),
        (pa.time64("us"), "time"),
        (pa.timestamp("us"), "timestamp"),
        (pa.timestamp("us", tz="UTC"), "timestamptz"),
        (pa.decimal128(10, 2), "decimal(10,2)"),
        (pa.uuid(), "uuid"),
    ],
)
def test_schema_to_columns_maps_every_supported_type(
    arrow_type: pa.DataType, expected: str
) -> None:
    """Every type in the brief's mapping table converts to its documented JSON name.

    `pa.uuid()` -> `"uuid"` was missing from the initial mapping: the server's create-table route,
    append allowlist, and
    core's `to_iceberg_schema` all already support a `uuid` column, so the
    SDK-side conversion refusing it was stricter than the server itself.
    """
    schema = pa.schema([pa.field("c", arrow_type, nullable=True)])

    assert schema_to_columns(schema) == [{"name": "c", "type": expected, "nullable": True}]


def test_schema_to_columns_respects_nullable_false() -> None:
    """A non-nullable field's `nullable` flag is carried through as `False`."""
    schema = pa.schema([pa.field("id", pa.int64(), nullable=False)])

    assert schema_to_columns(schema) == [{"name": "id", "type": "long", "nullable": False}]


def test_schema_to_columns_refuses_an_unsupported_type_naming_the_column() -> None:
    """An unsupported Arrow type raises a local `ValidationError` naming the column."""
    schema = pa.schema([pa.field("bad", pa.list_(pa.int64()))])

    with pytest.raises(ValidationError, match="bad"):
        schema_to_columns(schema)


def test_schema_to_columns_refuses_wrong_unit_time64() -> None:
    """A `time64[ns]` field (wrong unit) is refused, not silently mapped to `time`."""
    schema = pa.schema([pa.field("t", pa.time64("ns"))])

    with pytest.raises(ValidationError, match="t"):
        schema_to_columns(schema)


def test_schema_to_columns_refuses_wrong_unit_timestamp() -> None:
    """A `timestamp[ns]` field (wrong unit) is refused, not silently mapped to `timestamp`."""
    schema = pa.schema([pa.field("t", pa.timestamp("ns"))])

    with pytest.raises(ValidationError, match="t"):
        schema_to_columns(schema)


def test_schema_to_columns_refuses_a_non_utc_timezone_naming_the_column() -> None:
    """A timestamp with a non-UTC timezone is refused, not silently treated as `timestamptz`.

    Only the UTC-alias spellings pyiceberg itself
    recognises (`UTC`, `+00:00`, `Etc/UTC`, `Z`) may become `timestamptz` --
    Iceberg's `timestamptz` always means UTC, so silently mapping e.g.
    `America/New_York` would reinterpret every value at the wrong instant.
    """
    schema = pa.schema([pa.field("t", pa.timestamp("us", tz="America/New_York"))])

    with pytest.raises(ValidationError, match="t"):
        schema_to_columns(schema)


@pytest.mark.parametrize("utc_alias", ["UTC", "+00:00", "Etc/UTC", "Z"])
def test_schema_to_columns_accepts_every_utc_alias(utc_alias: str) -> None:
    """Every UTC-alias spelling pyiceberg recognises maps to `timestamptz`."""
    schema = pa.schema([pa.field("t", pa.timestamp("us", tz=utc_alias))])

    assert schema_to_columns(schema) == [{"name": "t", "type": "timestamptz", "nullable": True}]


# --- lakana._arrow: json_to_arrow_type -----------------------------------


@pytest.mark.parametrize(
    "type_name",
    [
        "boolean",
        "int",
        "long",
        "float",
        "double",
        "decimal(10,2)",
        "date",
        "time",
        "timestamp",
        "timestamptz",
        "string",
        "uuid",
        "binary",
    ],
)
def test_json_to_arrow_type_inverts_the_sdk_mapping(type_name: str) -> None:
    """Every JSON column type maps to an Arrow type that maps straight back."""
    assert _arrow_type_to_json(json_to_arrow_type(type_name), "c") == type_name


def test_json_to_arrow_type_refuses_an_unknown_type() -> None:
    """A nested or misspelled type is a `ValidationError` naming it."""
    with pytest.raises(ValidationError, match="list<string>"):
        json_to_arrow_type("list<string>")


# --- lakana._arrow: cast_timestamp_ns_columns_to_us ---------------------------


def test_cast_timestamp_ns_columns_to_us_casts_whole_microseconds() -> None:
    """A `timestamp[ns]` column holding whole microseconds is cast without error."""
    schema = pa.schema([pa.field("t", pa.timestamp("ns"))])
    table = pa.table({"t": pa.array([1_000, 2_000_000], type=pa.timestamp("ns"))}, schema=schema)

    cast = cast_timestamp_ns_columns_to_us(table)

    assert cast.schema.field("t").type == pa.timestamp("us")
    assert cast.column("t").to_pylist() == table.column("t").cast(pa.timestamp("us")).to_pylist()


def test_cast_timestamp_ns_columns_to_us_preserves_timezone() -> None:
    """A tz-aware `timestamp[ns]` column keeps its timezone after casting."""
    schema = pa.schema([pa.field("t", pa.timestamp("ns", tz="UTC"))])
    table = pa.table({"t": pa.array([1_000], type=pa.timestamp("ns", tz="UTC"))}, schema=schema)

    cast = cast_timestamp_ns_columns_to_us(table)

    assert cast.schema.field("t").type == pa.timestamp("us", tz="UTC")


def test_cast_timestamp_ns_columns_to_us_leaves_other_columns_untouched() -> None:
    """A column that isn't a nanosecond timestamp is returned unchanged."""
    table = pa.table({"id": [1, 2]}, schema=pa.schema([pa.field("id", pa.int64())]))

    cast = cast_timestamp_ns_columns_to_us(table)

    assert cast.equals(table)


def test_cast_timestamp_ns_columns_to_us_refuses_truncation_naming_the_column() -> None:
    """A sub-microsecond value would be silently truncated -- refused instead, naming the column.

    `safe=True` raises rather than losing precision
    silently.
    """
    schema = pa.schema([pa.field("t", pa.timestamp("ns"))])
    table = pa.table({"t": pa.array([1], type=pa.timestamp("ns"))}, schema=schema)

    with pytest.raises(ValidationError, match="t"):
        cast_timestamp_ns_columns_to_us(table)


# --- Queries: submit/get ----------------------------------------------------


def test_queries_submit_sends_the_sql_and_returns_a_query_run() -> None:
    """`queries.submit` POSTs the SQL text and returns a handle for the returned id."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["body"] = request.read()
        return httpx.Response(202, json={"query_id": "q1"})

    queries = Queries(_transport(handler))
    run = queries.submit("dev", "SELECT 1")

    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v1/environments/dev/queries"
    assert seen["body"] == b'{"sql":"SELECT 1"}'
    assert isinstance(run, QueryRun)
    assert run.id == "q1"
    assert run.environment == "dev"


@pytest.mark.parametrize("swapped", ["SELECT * FROM gold.sales", "SELECT\n1"])
def test_the_sql_in_the_environments_place_is_refused_without_a_request(swapped: str) -> None:
    """Up to 0.25 the SQL text came first: it must not end up in a URL, nor in the message."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"{request.method} {request.url} was sent")

    client = Client(url=_CONFIG.url, token=_CONFIG.token)
    client.queries = Queries(_transport(handler))
    for call in (client.sql, client.queries.submit):
        with pytest.raises(ValidationError, match="look swapped") as refused:
            call(swapped, "dev")
        assert swapped not in str(refused.value)


@pytest.mark.parametrize(
    ("environment", "sql", "path"),
    [
        ("team a", "SELECT 1", "team%20a"),
        # Only the server can tell what these are.
        ("dev", "VALUES(1)", "dev"),
        ('FROM"gold.sales"', "dev", "FROM%22gold.sales%22"),
    ],
)
def test_every_other_pair_of_texts_goes_to_the_server(
    environment: str, sql: str, path: str
) -> None:
    """An environment's name may hold a space, and SQL may hold none."""
    sent: list[tuple[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.raw_path.decode(), json.loads(request.content)))
        return httpx.Response(202, json={"query_id": "q1"})

    run = Queries(_transport(handler)).submit(environment, sql)

    assert run.environment == environment
    assert sent == [(f"/api/v1/environments/{path}/queries", {"sql": sql})]


def test_queries_get_builds_a_handle_without_sending_a_request() -> None:
    """`queries.get` builds a handle for an id the caller already has, with no HTTP call."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("queries.get must not send a request")

    queries = Queries(_transport(handler))
    run = queries.get("dev", "q1")

    assert run.id == "q1"
    assert run.environment == "dev"


# --- QueryRun.status/wait/result --------------------------------------------


def test_query_run_status_parses_the_status_body_including_lineage() -> None:
    """`QueryRun.status` parses every field, including lineage when present."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/environments/dev/queries/q1"
        return httpx.Response(
            200,
            json={
                "query_id": "q1",
                "status": "SUCCEEDED",
                "error_message": None,
                "lineage": {"out": [{"column": "id"}]},
            },
        )

    run = QueryRun(_transport(handler), id="q1", environment="dev")
    status = run.status()

    assert status.status == "SUCCEEDED"
    assert status.lineage == {"out": [{"column": "id"}]}


def test_query_run_wait_returns_immediately_when_already_succeeded() -> None:
    """`wait` returns on the first poll if the query has already succeeded."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"query_id": "q1", "status": "SUCCEEDED", "error_message": None, "lineage": None},
        )

    run = QueryRun(_transport(handler), id="q1", environment="dev")
    status = run.wait()

    assert status.status == "SUCCEEDED"


def test_query_run_wait_backs_off_and_raises_query_failed_with_the_server_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`wait` doubles its poll interval up to `max_interval` and surfaces the server's error."""
    sleeps: list[float] = []
    monkeypatch.setattr("lakana.resources.queries.time.sleep", sleeps.append)
    bodies = iter(
        [
            {"query_id": "q1", "status": "QUEUED", "error_message": None, "lineage": None},
            {"query_id": "q1", "status": "RUNNING", "error_message": None, "lineage": None},
            {
                "query_id": "q1",
                "status": "FAILED",
                "error_message": "column not found",
                "lineage": None,
            },
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=next(bodies))

    run = QueryRun(_transport(handler), id="q1", environment="dev")

    with pytest.raises(QueryFailed, match="column not found"):
        run.wait(poll_interval=0.1, max_interval=1.0)

    assert sleeps == [0.1, 0.2]


@pytest.mark.parametrize(("ends", "noticed", "requests"), [(0.3, 0.45, 5), (60, 62, 39)])
def test_query_run_wait_notices_a_short_query_soon_and_asks_rarely_for_a_long_one(
    monkeypatch: pytest.MonkeyPatch, ends: float, noticed: float, requests: int
) -> None:
    """With its defaults, on a clock that only the pauses move."""
    clock = [0.0]
    asked: list[float] = []
    monkeypatch.setattr(
        "lakana.resources.queries.time.sleep", lambda pause: clock.append(clock[-1] + pause)
    )

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(clock[-1])
        status = "SUCCEEDED" if clock[-1] >= ends else "RUNNING"
        return httpx.Response(
            200, json={"query_id": "q1", "status": status, "error_message": None, "lineage": None}
        )

    QueryRun(_transport(handler), id="q1", environment="dev").wait()

    assert asked[-1] <= noticed
    assert len(asked) <= requests


def test_query_failed_carries_the_servers_cause_and_none_from_an_older_server() -> None:
    """`QueryFailed.cause` is the status's `error_cause`; a missing field is `None`."""
    failed = {"query_id": "q1", "status": "FAILED", "error_message": "gone", "lineage": None}
    for extra, expected in (({"error_cause": "not_found"}, "not_found"), ({}, None)):

        def handler(request: httpx.Request, extra: dict = extra) -> httpx.Response:
            return httpx.Response(200, json={**failed, **extra})

        run = QueryRun(_transport(handler), id="q1", environment="dev")
        with pytest.raises(QueryFailed, match="gone") as caught:
            run.wait()
        assert caught.value.cause == expected
        assert run.status().error_cause == expected


# --- QueryRun.cancel and a cancelled run ------------------------------


def _cancel_handler(
    seen: list[httpx.Request], status: str = "CANCELLED"
) -> Callable[[httpx.Request], httpx.Response]:
    """Build a transport handler that records requests and answers a cancel with `status`.

    Parameters
    ----------
    seen
        Receives every request.
    status
        The status the fake server answers with.

    Returns
    -------
    Callable
        The handler.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "query_id": "q1",
                "status": status,
                "error_message": "The query was cancelled.",
                "error_cause": "cancelled",
            },
        )

    return handler


def test_cancel_posts_to_the_cancel_route_and_returns_the_status() -> None:
    """`QueryRun.cancel` sends `queries.cancel` with the path parameters, no body."""
    seen: list[httpx.Request] = []
    run = QueryRun(_transport(_cancel_handler(seen)), id="q1", environment="dev")

    status = run.cancel()

    (request,) = seen
    assert (request.method, request.url.path) == (
        ROUTES["queries.cancel"].method,
        "/api/v1/environments/dev/queries/q1/cancel",
    )
    assert request.read() == b""
    assert (status.id, status.status, status.error_cause) == ("q1", "CANCELLED", "cancelled")


def test_queries_cancel_is_the_same_call_by_id() -> None:
    """`Queries.cancel("id", "dev")` sends the same request, and returns the status."""
    seen: list[httpx.Request] = []

    status = Queries(_transport(_cancel_handler(seen, "RUNNING"))).cancel("dev", "q1")

    (request,) = seen
    assert (request.method, request.url.path) == (
        "POST",
        "/api/v1/environments/dev/queries/q1/cancel",
    )
    assert status.status == "RUNNING"


def test_wait_ends_on_a_cancelled_run_with_the_cause_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `CANCELLED` status ends `wait` with `QueryFailed` after one poll, without a sleep."""
    sleeps: list[float] = []
    monkeypatch.setattr("lakana.resources.queries.time.sleep", sleeps.append)
    seen: list[httpx.Request] = []
    run = QueryRun(_transport(_cancel_handler(seen)), id="q1", environment="dev")

    with pytest.raises(QueryFailed, match=r"The query was cancelled\.") as caught:
        run.wait(timeout=0)

    assert caught.value.cause == "cancelled"
    assert len(seen) == 1
    assert sleeps == []


def test_wait_on_a_cancelled_run_without_a_message_still_says_so() -> None:
    """A server that sends neither message nor cause still gives `cancelled`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "query_id": "q1",
                "status": "CANCELLED",
                "error_message": None,
                "error_cause": None,
            },
        )

    run = QueryRun(_transport(handler), id="q1", environment="dev")

    with pytest.raises(QueryFailed) as caught:
        run.wait(timeout=0)

    assert str(caught.value) == "The query was cancelled."
    assert caught.value.cause == "cancelled"


def test_sql_timeout_names_the_query_id(monkeypatch: pytest.MonkeyPatch) -> None:
    """`Client.sql`'s `TimeoutError` names the query id it was polling."""
    monkeypatch.setattr("lakana.resources.queries.time.sleep", lambda _seconds: None)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"query_id": "abc123"})
        return httpx.Response(
            200,
            json={
                "query_id": "abc123",
                "status": "RUNNING",
                "error_message": None,
                "lineage": None,
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    client = Client(url=_CONFIG.url, token=_CONFIG.token, http_client=http_client)

    with pytest.raises(TimeoutError, match="abc123"):
        client.sql("dev", "SELECT 1", timeout=0)


def test_query_run_result_reads_the_arrow_ipc_file_response() -> None:
    """`QueryRun.result` decodes the server's Arrow IPC **file** response."""
    table = pa.table({"id": [1, 2, 3]})
    sink = pa.BufferOutputStream()
    with pyarrow.ipc.new_file(sink, table.schema) as writer:
        writer.write_table(table)
    file_bytes = sink.getvalue().to_pybytes()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/environments/dev/queries/q1/result"
        return httpx.Response(200, content=file_bytes)

    run = QueryRun(_transport(handler), id="q1", environment="dev")
    result = run.result()

    assert result.equals(table)


def test_result_part_reads_one_part() -> None:
    """`QueryRun.result_part` asks for that part and decodes its Arrow IPC file."""
    table = pa.table({"id": [4, 5]})
    sink = pa.BufferOutputStream()
    with pyarrow.ipc.new_file(sink, table.schema) as writer:
        writer.write_table(table)
    file_bytes = sink.getvalue().to_pybytes()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=file_bytes)

    run = QueryRun(_transport(handler), id="q1", environment="dev")
    assert run.result_part(2).equals(table)
    (request,) = seen
    assert request.url.path == "/api/v1/environments/dev/queries/q1/result"
    assert dict(request.url.params) == {"part": "2"}
    assert _usage.bytes_read() == len(file_bytes)


def test_result_part_of_removed_parts_says_so() -> None:
    message = (
        "The parts of this result were removed when its task ended; run the task again to read "
        "them."
    )
    run = QueryRun(
        _transport(lambda request: httpx.Response(410, json={"detail": message})),
        id="q1",
        environment="dev",
    )
    with pytest.raises(LakanaError) as gone:
        run.result_part(0)
    assert (str(gone.value), gone.value.status) == (message, 410)


def test_submit_sends_batch_rows_only_when_given() -> None:
    bodies: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(request.read())
        return httpx.Response(202, json={"query_id": "q1"})

    queries = Queries(_transport(handler))
    queries.submit("dev", "SELECT 1")
    queries.submit("dev", "SELECT 1", batch_rows=5_000)
    assert [json.loads(body) for body in bodies] == [
        {"sql": "SELECT 1"},
        {"sql": "SELECT 1", "batch_rows": 5_000},
    ]


def test_the_status_says_how_many_parts() -> None:
    body = {
        "query_id": "q1",
        "status": "SUCCEEDED",
        "origin": "task",
        "created_at": "2026-12-05T10:00:00Z",
        "result_parts": 3,
    }
    run = QueryRun(
        _transport(lambda request: httpx.Response(200, json=body)), id="q1", environment="dev"
    )
    assert run.status().result_parts == 3
    del body["result_parts"]
    assert run.status().result_parts is None


# --- Client wiring -----------------------------------------------------


@pytest.mark.parametrize("environment", ["dev", "team a"])
def test_client_sql_submits_waits_and_returns_the_result(environment: str) -> None:
    """`Client.sql` submits, waits for success, and returns the decoded result."""
    table = pa.table({"id": [1, 2]})
    sink = pa.BufferOutputStream()
    with pyarrow.ipc.new_file(sink, table.schema) as writer:
        writer.write_table(table)
    file_bytes = sink.getvalue().to_pybytes()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(202, json={"query_id": "q1"})
        if request.url.path.endswith("/result"):
            return httpx.Response(200, content=file_bytes)
        return httpx.Response(
            200,
            json={"query_id": "q1", "status": "SUCCEEDED", "error_message": None, "lineage": None},
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    client = Client(url=_CONFIG.url, token=_CONFIG.token, http_client=http_client)

    result = client.sql(environment, "SELECT * FROM t")

    assert result.equals(table)


def test_tables_append_normalizes_polars_view_types_to_plain_arrow_types() -> None:
    """Polars `string_view`/`binary_view` columns are sent as `string`/`binary`.

    The append endpoint refuses view types by design (CPU-amplification guard),
    so the SDK normalizes them client-side; the values are unchanged.
    """
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            seen["table"] = reader.read_all()
        return httpx.Response(200, json={"rows": 2, "files": 1, "snapshot_id": "1"})

    frame = pl.DataFrame({"region": ["eu", None], "blob": [b"x", None], "id": [1, 2]})

    Tables(_transport(handler)).append("dev", "bronze.sales", frame)

    sent = seen["table"]
    assert sent.schema.field("region").type == pa.string()
    assert sent.schema.field("blob").type == pa.binary()
    assert sent.column("region").to_pylist() == ["eu", None]
    assert sent.column("blob").to_pylist() == [b"x", None]


_POLARS_BEFORE_1_37 = tuple(int(part) for part in pl.__version__.split(".")[:2]) < (1, 37)
"""`pa.schema(pl.Schema)` needs Polars' Arrow schema export, which works from Polars 1.37."""


@pytest.mark.skipif(
    _POLARS_BEFORE_1_37,
    reason="a pl.Schema has the Arrow C interface only from Polars 1.37 (1.34 to 1.36 are broken)",
)
def test_tables_create_accepts_a_polars_schema() -> None:
    """A polars `Schema` converts through the Arrow C interface, with view types mapped."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            201,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": "file:///m.json",
                "schema": [],
            },
        )

    schema = pl.Schema({"id": pl.Int64, "region": pl.String, "blob": pl.Binary})

    Tables(_transport(handler)).create("dev", "bronze.sales", schema=schema)

    assert seen["body"]["schema"] == [
        {"name": "id", "type": "long", "nullable": True},
        {"name": "region", "type": "string", "nullable": True},
        {"name": "blob", "type": "binary", "nullable": True},
    ]


def test_tables_create_names_the_polars_version_a_polars_schema_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Below Polars 1.37 `pa.schema(pl.Schema)` raises a raw `TypeError`; say what to do."""

    def broken(self: object, *args: object) -> object:
        raise TypeError("DataType expected, got Int64")  # what pyarrow made of it on Polars 1.30

    monkeypatch.setattr(pl.Schema, "__arrow_c_schema__", broken, raising=False)

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing is sent")

    with pytest.raises(ValidationError, match=r"Polars 1\.37 or newer.*pyarrow\.schema.*list of"):
        Tables(_transport(handler)).create("dev", "bronze.sales", schema=pl.Schema({"a": pl.Int64}))


def test_tables_create_does_not_hide_another_type_error() -> None:
    """Only a Polars `Schema` gets that message; any other input keeps pyarrow's own error."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing is sent")

    with pytest.raises(TypeError):
        Tables(_transport(handler)).create("dev", "bronze.sales", schema=42)


def test_tables_get_tolerates_a_server_without_the_schema_field() -> None:
    """An older server sends no `schema`; the SDK returns empty `columns`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": "file:///m.json",
            },
        )

    table = Tables(_transport(handler)).get("dev", "bronze.sales")

    assert table.columns == []


def test_queries_submit_sends_a_write_target() -> None:
    """`into`/`mode` become the request's `target` object."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["json"] = json.loads(request.content)
        return httpx.Response(202, json={"query_id": "q1"})

    Queries(_transport(handler)).submit(
        "dev", "SELECT 1", into="gold.daily", mode="append", incremental_key="ts"
    )

    assert seen["json"] == {
        "sql": "SELECT 1",
        "target": {
            "table": "gold.daily",
            "mode": "append",
            "incremental_key": "ts",
            "evolve_schema": False,
        },
    }


@pytest.mark.parametrize(
    "options",
    [
        {"mode": "replace"},
        {"into": "gold.daily"},
        {"incremental_key": "ts"},
        {"evolve_schema": True},
    ],
)
def test_write_options_without_their_partner_fail_before_any_request(
    options: dict[str, Any],
) -> None:
    """`into` requires `mode`, and the other options require `into`."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request should be sent")

    with pytest.raises(ValidationError):
        Queries(_transport(handler)).submit("dev", "SELECT 1", **options)


def test_client_sql_with_into_waits_and_returns_the_write_status() -> None:
    """A write has no result: `client.sql(into=...)` returns the finished status."""
    status = {
        "query_id": "q1",
        "status": "SUCCEEDED",
        "error_message": None,
        "lineage": None,
        "write_mode": "replace",
        "target": "gold.daily",
        "rows_written": 3,
        "snapshot_id": "11",
        "watermark": None,
        "schema_diff": None,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert not request.url.path.endswith("/result")
        if request.method == "POST":
            return httpx.Response(202, json={"query_id": "q1"})
        return httpx.Response(200, json=status)

    http_client = httpx.Client(transport=httpx.MockTransport(handler), base_url=_CONFIG.url)
    client = Client(url=_CONFIG.url, token=_CONFIG.token, http_client=http_client)

    result = client.sql("dev", "SELECT 1", into="gold.daily", mode="replace")

    assert result == QueryStatus(
        id="q1",
        status="SUCCEEDED",
        error_message=None,
        lineage=None,
        write_mode="replace",
        target="gold.daily",
        rows_written=3,
        snapshot_id="11",
    )


def test_tables_get_parses_a_view() -> None:
    """A view carries its kind, SQL and references; it has no metadata location."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "v",
                "namespace": "gold",
                "uuid": "u1",
                "kind": "VIEW",
                "metadata_location": None,
                "schema": [{"name": "id", "type": "long", "nullable": True}],
                "sql": "SELECT id FROM bronze.src",
                "references": [{"id": "u0", "name": "bronze.src"}],
            },
        )

    table = Tables(_transport(handler)).get("dev", "gold.v")

    assert table == Table(
        name="v",
        namespace="gold",
        uuid="u1",
        metadata_location=None,
        columns=[Column(name="id", type="long", nullable=True)],
        kind="VIEW",
        sql="SELECT id FROM bronze.src",
        references=[TableReference(id="u0", name="bronze.src")],
    )


def test_tables_get_parses_a_view_with_hidden_references() -> None:
    """A reader who can't read every reference gets a count and no SQL."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "v",
                "namespace": "gold",
                "uuid": "u1",
                "kind": "VIEW",
                "metadata_location": None,
                "schema": [],
                "sql": None,
                "references": [],
                "hidden_references": 2,
            },
        )

    table = Tables(_transport(handler)).get("dev", "gold.v")

    assert (table.sql, table.references, table.hidden_references) == (None, [], 2)


def test_tables_get_defaults_hidden_references_to_zero() -> None:
    """An older server sends no `hidden_references`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"name": "s", "namespace": "bronze", "uuid": "u", "metadata_location": "m"},
        )

    assert Tables(_transport(handler)).get("dev", "bronze.s").hidden_references == 0


def test_tables_get_parses_the_state_of_a_table_that_is_not_published() -> None:
    """`state` and `state_message` are typed fields of the table."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "s",
                "namespace": "bronze",
                "uuid": "u",
                "metadata_location": "m",
                "state": "not_published",
                "state_message": "`bronze.s` has not been published.",
            },
        )

    table = Tables(_transport(handler)).get("dev", "bronze.s")

    assert (table.state, table.state_message) == (
        "not_published",
        "`bronze.s` has not been published.",
    )


def test_tables_get_parses_the_state_of_a_kept_table() -> None:
    """A table kept after a failed check reads as `kept`, with the message."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "s",
                "namespace": "bronze",
                "uuid": "u",
                "metadata_location": "m",
                "state": "kept",
                "state_message": "Kept after a failed check.",
            },
        )

    table = Tables(_transport(handler)).get("dev", "bronze.s")

    assert (table.state, table.state_message) == ("kept", "Kept after a failed check.")


def test_tables_get_defaults_the_state_to_published() -> None:
    """An older server sends neither field: the table reads as published, with no message."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"name": "s", "namespace": "bronze", "uuid": "u", "metadata_location": "m"},
        )

    table = Tables(_transport(handler)).get("dev", "bronze.s")

    assert (table.state, table.state_message) == ("published", None)


def test_tables_lineage_sends_direction_and_depth_and_parses_the_graph() -> None:
    """`tables.lineage` GETs the lineage route and parses nodes, edges and hidden count."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["params"] = dict(request.url.params)
        return httpx.Response(
            200,
            json={
                "root_id": "t",
                "direction": "downstream",
                "depth": 5,
                "nodes": [
                    {"id": "t", "name": "gold.t", "kind": "TABLE", "dropped": False},
                    {"id": "x", "name": "gold.x", "kind": None, "dropped": True},
                ],
                "edges": [
                    {
                        "source_id": "t",
                        "target_id": "x",
                        "source_snapshot_id": "1",
                        "target_snapshot_id": "2",
                        "query_run_id": None,
                        "created_at": "2026-09-29T10:00:00Z",
                    }
                ],
                "hidden_nodes": 1,
                "truncated": True,
            },
        )

    lineage = Tables(_transport(handler)).lineage("dev", "gold.t", direction="downstream", depth=5)

    assert seen["path"] == "/api/v1/environments/dev/namespaces/gold/tables/t/lineage"
    assert seen["params"] == {"direction": "downstream", "depth": "5"}
    assert lineage == Lineage(
        root_id="t",
        direction="downstream",
        depth=5,
        nodes=[
            LineageNode(id="t", name="gold.t", kind="TABLE", dropped=False),
            LineageNode(id="x", name="gold.x", kind=None, dropped=True),
        ],
        edges=[
            LineageEdge(
                source_id="t",
                target_id="x",
                source_snapshot_id="1",
                target_snapshot_id="2",
                query_run_id=None,
                created_at=datetime.fromisoformat("2026-09-29T10:00:00Z"),
            )
        ],
        hidden_nodes=1,
        truncated=True,
    )


def test_tables_lineage_defaults_truncated_to_false() -> None:
    """An older server sends no `truncated`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "root_id": "t",
                "direction": "upstream",
                "depth": 3,
                "nodes": [{"id": "t", "name": "gold.t", "kind": "TABLE", "dropped": False}],
                "edges": [],
                "hidden_nodes": 0,
            },
        )

    assert Tables(_transport(handler)).lineage("dev", "gold.t").truncated is False


def test_tables_lineage_parses_a_connection_node_and_its_kind() -> None:
    """A connection source carries its kind; an older server's nodes read as having none."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "root_id": "t",
                "direction": "upstream",
                "depth": 3,
                "nodes": [
                    {"id": "t", "name": "gold.t", "kind": "TABLE", "dropped": False},
                    {
                        "id": "c",
                        "name": "crm-db",
                        "kind": "CONNECTION",
                        "dropped": False,
                        "connection_kind": "postgresql",
                    },
                ],
                "edges": [],
                "hidden_nodes": 0,
            },
        )

    nodes = Tables(_transport(handler)).lineage("dev", "gold.t").nodes

    assert nodes == [
        LineageNode(id="t", name="gold.t", kind="TABLE", dropped=False),
        LineageNode(
            id="c", name="crm-db", kind="CONNECTION", dropped=False, connection_kind="postgresql"
        ),
    ]
    assert nodes[0].connection_kind is None


def test_tables_maintain_posts_the_request_and_returns_a_run_handle() -> None:
    """`tables.maintain` returns a `QueryRun`, polled like any query."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["json"] = json.loads(request.content)
        return httpx.Response(202, json={"query_id": "m1"})

    run = Tables(_transport(handler)).maintain("dev", "gold.daily", keep_last=2, dry_run=True)

    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v1/environments/dev/namespaces/gold/tables/daily/maintenance"
    assert seen["json"] == {
        "keep_days": 7,
        "keep_last": 2,
        "dry_run": True,
        "older_than_hours": 72,
    }
    assert isinstance(run, QueryRun)
    assert (run.id, run.environment) == ("m1", "dev")


def test_tables_maintain_sends_a_custom_older_than_hours() -> None:
    """`older_than_hours` goes out in the body."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["json"] = json.loads(request.content)
        return httpx.Response(202, json={"query_id": "m1"})

    Tables(_transport(handler)).maintain("dev", "gold.daily", older_than_hours=24)

    assert seen["json"]["older_than_hours"] == 24


def test_tables_maintain_surfaces_a_rejected_older_than_hours() -> None:
    """The server's 422 for `older_than_hours=0` is a `ValidationError`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "older_than_hours must be at least 1"})

    with pytest.raises(ValidationError):
        Tables(_transport(handler)).maintain("dev", "gold.daily", older_than_hours=0)


def test_tables_compact_posts_the_request_and_returns_a_run_handle() -> None:
    seen: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content)))
        return httpx.Response(202, json={"query_id": "m1"})

    tables = Tables(_transport(handler))
    run = tables.compact("dev", "gold.daily")
    tables.compact("dev", "gold.daily", dry_run=True)

    path = "/api/v1/environments/dev/namespaces/gold/tables/daily/compaction"
    assert seen == [("POST", path, {"dry_run": False}), ("POST", path, {"dry_run": True})]
    assert isinstance(run, QueryRun) and (run.id, run.environment) == ("m1", "dev")


def test_the_health_carries_the_last_compaction() -> None:
    """A server that adds a field to it is read as well; an older one sends none of it."""
    compaction = {
        "run_id": "r1",
        "finished_at": "2027-01-02T12:00:00Z",
        "status": "complete",
        "files_before": 200,
        "files_after": 3,
        "bytes_before": 2048,
        "bytes_after": 1024,
        "note": None,
        "later": 1,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={**_HEALTH_BODY, "last_compaction": compaction})

    last = Tables(_transport(handler)).health("dev", "bronze.sales").last_compaction

    assert last is not None and last.note is None
    assert (last.status, last.files_before, last.files_after) == ("complete", 200, 3)
    assert last.finished_at == datetime.fromisoformat("2027-01-02T12:00:00+00:00")


def test_query_status_parses_a_maintenance_report() -> None:
    """A maintenance run's status carries its request and report, note included."""
    report = {
        "request": {"keep_days": 7},
        "report": {"files_deleted": 2, "note": "table changed during maintenance, retry"},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "query_id": "m1",
                "status": "SUCCEEDED",
                "error_message": None,
                "lineage": None,
                "write_mode": "maintain",
                "maintenance": report,
            },
        )

    status = QueryRun(_transport(handler), id="m1", environment="dev").status()

    assert status.write_mode == "maintain"
    assert status.maintenance == report


@pytest.mark.parametrize(
    ("method", "expected", "sent"),
    [
        ("append", 7, "7"),
        ("append", "none", "none"),
        ("replace", 7, "7"),
        ("replace", "none", "none"),
    ],
)
def test_tables_writes_send_expected_snapshot_id_and_do_not_retry_a_conflict(
    method: str, expected: int | str, sent: str
) -> None:
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        assert request.url.params["expected_snapshot_id"] == sent
        return httpx.Response(409, json={"detail": "gold.t changed during the write; retry."})

    tables = Tables(_transport(handler))
    with pytest.raises(Conflict):
        getattr(tables, method)(
            "dev", "gold.t", pa.table({"id": [1]}), expected_snapshot_id=expected
        )
    assert attempts["n"] == 1


def test_tables_writes_omit_expected_snapshot_id_by_default() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "expected_snapshot_id" not in request.url.params
        return httpx.Response(200, json={"rows": 1, "files": 1, "snapshot_id": "7"})

    tables = Tables(_transport(handler))
    tables.append("dev", "gold.t", pa.table({"id": [1]}))
    tables.replace("dev", "gold.t", pa.table({"id": [1]}))


def test_tables_get_exposes_the_snapshot_id() -> None:
    body = {"name": "t", "namespace": "gold", "uuid": "u1", "metadata_location": "m", "schema": []}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    assert Tables(_transport(handler)).get("dev", "gold.t").snapshot_id is None
    body["snapshot_id"] = "42"
    assert Tables(_transport(handler)).get("dev", "gold.t").snapshot_id == "42"


@pytest.mark.parametrize(("method", "route"), [("append", "POST"), ("replace", "PUT")])
def test_tables_writes_hit_their_own_route(method: str, route: str) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={"rows": 1, "files": 1, "snapshot_id": "7"})

    getattr(Tables(_transport(handler)), method)("dev", "gold.t", pa.table({"id": [1]}))
    assert seen == [f"{route} /api/v1/environments/dev/namespaces/gold/tables/t/data"]


# -- wait reasons ----------------------------------------------------

_QUEUED_BODY: dict[str, Any] = {
    "query_id": "q1",
    "status": "QUEUED",
    "error_message": None,
    "lineage": None,
}


def test_a_query_status_parses_waiting_for() -> None:
    """Every optional field of the reason is parsed; times are aware, names a tuple."""
    body = {
        **_QUEUED_BODY,
        "waiting_for": {
            "code": "workers_busy",
            "message": "All 2 workers are busy, and about 4 queries or deploys are ahead.",
            "workers": 2,
            "ahead": 4,
            "upstream": ["a", "b"],
            "upstream_count": 2,
            "attempt": 2,
            "max_attempts": 3,
            "next_attempt_at": "2026-10-09T14:03:20+00:00",
        },
    }
    run = QueryRun(
        _transport(lambda request: httpx.Response(200, json=body)), id="q1", environment="dev"
    )
    waiting = run.status().waiting_for
    assert waiting == WaitingFor(
        code="workers_busy",
        message="All 2 workers are busy, and about 4 queries or deploys are ahead.",
        workers=2,
        ahead=4,
        upstream=("a", "b"),
        upstream_count=2,
        attempt=2,
        max_attempts=3,
        next_attempt_at=datetime.fromisoformat("2026-10-09T14:03:20+00:00"),
    )
    assert waiting.next_attempt_at is not None and waiting.next_attempt_at.tzinfo is not None


def test_the_count_of_hidden_upstream_tables_is_parsed() -> None:
    """An upstream the caller may not read is counted in `hidden_upstream`, never named."""
    body = {
        "code": "upstream",
        "message": "Waiting for upstream tasks: a and 1 table you may not read.",
        "upstream": ["a"],
        "upstream_count": 2,
        "hidden_upstream": 1,
    }
    waiting = _waiting_for_from_json(body)
    assert waiting is not None
    assert (waiting.upstream, waiting.upstream_count, waiting.hidden_upstream) == (("a",), 2, 1)
    older = _waiting_for_from_json({"code": "upstream", "message": "m", "upstream": ["a"]})
    assert older is not None and older.hidden_upstream is None


def test_new_fields_of_a_reason_are_parsed() -> None:
    """The two newer codes carry `other_workers`, `running` and `limit`."""
    kind = _waiting_for_from_json(
        {"code": "no_worker_of_kind", "message": "m", "workers": 0, "other_workers": 2}
    )
    assert kind == WaitingFor(code="no_worker_of_kind", message="m", workers=0, other_workers=2)
    own = _waiting_for_from_json({"code": "user_limit", "message": "m", "running": 2, "limit": 2})
    assert own == WaitingFor(code="user_limit", message="m", running=2, limit=2)
    manager = _waiting_for_from_json({"code": "user_limit", "message": "m", "limit": 2})
    assert manager == WaitingFor(code="user_limit", message="m", limit=2)
    assert manager is not None and manager.running is None


def test_a_reason_from_an_older_server_has_no_new_fields() -> None:
    """A body without the three fields parses, with each of them `None`."""
    waiting = _waiting_for_from_json({"code": "workers_busy", "message": "m", "workers": 2})
    assert waiting == WaitingFor(code="workers_busy", message="m", workers=2)
    assert waiting is not None
    assert (waiting.other_workers, waiting.running, waiting.limit) == (None, None, None)


@pytest.mark.parametrize(
    "extra",
    [
        {"limit": "two"},
        {"running": True},
        {"other_workers": None},
        {"limit": 2.5, "running": [], "other_workers": {}},
    ],
)
def test_malformed_new_fields_are_left_out(extra: dict) -> None:
    """The reason is kept; the field of the wrong shape is `None`."""
    waiting = _waiting_for_from_json({"code": "user_limit", "message": "m", **extra})
    assert waiting is not None
    assert (waiting.code, waiting.message) == ("user_limit", "m")
    assert (waiting.other_workers, waiting.running, waiting.limit) == (None, None, None)


def test_a_status_without_the_field_parses_as_none() -> None:
    """An older server sends no `waiting_for`; a finished query sends `null`."""
    for body in (_QUEUED_BODY, {**_QUEUED_BODY, "waiting_for": None}):
        run = QueryRun(
            _transport(lambda request, body=body: httpx.Response(200, json=body)),
            id="q1",
            environment="dev",
        )
        assert run.status().waiting_for is None


def test_a_code_from_a_newer_server_is_kept_as_an_opaque_string() -> None:
    """An unknown code, and fields this SDK does not know, neither break the parse nor vanish."""
    body = {
        **_QUEUED_BODY,
        "waiting_for": {"code": "quota_full", "message": "Quota reached.", "quota": 7},
    }
    run = QueryRun(
        _transport(lambda request: httpx.Response(200, json=body)), id="q1", environment="dev"
    )
    waiting = run.status().waiting_for
    assert waiting == WaitingFor(code="quota_full", message="Quota reached.")


def test_a_run_task_parses_waiting_for() -> None:
    """Each task of a run carries its reason; a server that predates it sends none."""
    task = {
        "asset": "gold.daily",
        "status": "pending",
        "attempt": 0,
        "max_attempts": 3,
        "timeout_seconds": 600,
        "next_attempt_at": None,
        "started_at": None,
        "finished_at": None,
        "error_message": None,
        "query_run_id": None,
        "rows_written": None,
    }
    body = {
        "id": "r1",
        "environment": "dev",
        "repository": "analytics",
        "project_version_id": "v1",
        "commit_sha": "a" * 40,
        "kind": "full",
        "status": "running",
        "cancel_requested": False,
        "triggered_by": "admin",
        "run_as": "admin",
        "resumed_from_run_id": None,
        "selection": {},
        "error_message": None,
        "created_at": "2026-10-09T14:00:00+00:00",
        "started_at": None,
        "finished_at": None,
        "tasks": [
            {
                **task,
                "waiting_for": {
                    "code": "upstream",
                    "message": "Waiting for upstream tasks: silver.clean.",
                    "upstream": ["silver.clean"],
                },
            },
            {**task, "asset": "gold.weekly"},
        ],
    }
    waiting, old = _run_from_json(body).tasks
    assert waiting.waiting_for == WaitingFor(
        code="upstream",
        message="Waiting for upstream tasks: silver.clean.",
        upstream=("silver.clean",),
    )
    assert old.waiting_for is None


def test_a_run_task_parses_setting_back_and_defaults_it_for_an_older_server() -> None:
    task = {
        "asset": "gold.weekly",
        "status": "running",
        "attempt": 1,
        "max_attempts": 3,
        "timeout_seconds": 60,
        "next_attempt_at": None,
        "started_at": None,
        "finished_at": None,
        "error_message": None,
        "query_run_id": None,
        "rows_written": None,
    }
    body = {
        "id": "r1",
        "environment": "dev",
        "repository": "analytics",
        "project_version_id": "v1",
        "commit_sha": "a" * 40,
        "kind": "full",
        "status": "running",
        "cancel_requested": False,
        "triggered_by": "admin",
        "run_as": "admin",
        "resumed_from_run_id": None,
        "selection": {},
        "error_message": None,
        "created_at": "2026-10-09T14:00:00+00:00",
        "started_at": None,
        "finished_at": None,
        "tasks": [{**task, "setting_back": True}, task],
    }
    setting, old = _run_from_json(body).tasks
    assert (setting.setting_back, old.setting_back) == (True, False)


def test_a_run_task_parses_policy_warnings_and_skips_what_it_cannot_read() -> None:
    task = {
        "asset": "gold.orders",
        "status": "succeeded",
        "attempt": 1,
        "max_attempts": 3,
        "timeout_seconds": 60,
        "next_attempt_at": None,
        "started_at": None,
        "finished_at": None,
        "error_message": None,
        "query_run_id": None,
        "rows_written": None,
    }
    warning = {
        "kind": "column_mask",
        "column": "ssn",
        "change": "removed",
        "policy_id": "p0",
        "message": "Column mask p0 on `gold.orders` uses column `ssn` ...",
    }
    body = {
        "id": "r1",
        "environment": "dev",
        "repository": "analytics",
        "project_version_id": "v1",
        "commit_sha": "a" * 40,
        "kind": "full",
        "status": "succeeded",
        "cancel_requested": False,
        "triggered_by": "admin",
        "run_as": "admin",
        "resumed_from_run_id": None,
        "selection": {},
        "error_message": None,
        "created_at": "2026-10-09T14:00:00+00:00",
        "started_at": None,
        "finished_at": None,
        "tasks": [
            {
                **task,
                "schema_note": "This run changed the table's columns.",
                "policy_warnings": [
                    warning,
                    {**warning, "policy_id": "p1"},
                    {**warning, "policy_id": None},
                    {"kind": 1},
                    7,
                ],
            },
            {**task, "schema_note": 5},
            task,
        ],
    }
    warned, odd, old = _run_from_json(body).tasks
    assert warned.schema_note == "This run changed the table's columns."
    assert (odd.schema_note, old.schema_note) == (None, None)
    assert warned.policy_warnings == (
        PolicyWarning("column_mask", "ssn", "removed", "p0", warning["message"]),
        PolicyWarning("column_mask", "ssn", "removed", "p1", warning["message"]),
    )
    assert old.policy_warnings == ()


def test_a_run_task_parses_impact_warnings_and_skips_what_it_cannot_read() -> None:
    """#446: what other repositories use a retyped column for; an older server sends none."""
    task = {
        "asset": "gold.orders",
        "status": "succeeded",
        "attempt": 1,
        "max_attempts": 3,
        "timeout_seconds": 60,
        "next_attempt_at": None,
        "started_at": None,
        "finished_at": None,
        "error_message": None,
        "query_run_id": None,
        "rows_written": None,
    }
    warning = {
        "table": "gold.orders",
        "column": "region",
        "uses": [
            {"kind": "measure", "name": "gold.sales.region", "repository": "sales"},
            {"kind": "measure", "name": 5, "repository": "sales"},
            "odd",
        ],
        "message": "This run changed the type of column `region` of `gold.orders`, ...",
    }
    body = {
        "id": "r1",
        "environment": "dev",
        "repository": "analytics",
        "project_version_id": "v1",
        "commit_sha": "a" * 40,
        "kind": "full",
        "status": "succeeded",
        "cancel_requested": False,
        "triggered_by": "admin",
        "run_as": "admin",
        "resumed_from_run_id": None,
        "selection": {},
        "error_message": None,
        "created_at": "2026-10-09T14:00:00+00:00",
        "started_at": None,
        "finished_at": None,
        "tasks": [
            {**task, "impact_warnings": [warning, {**warning, "message": None}, 7]},
            task,
        ],
    }
    warned, old = _run_from_json(body).tasks
    assert warned.impact_warnings == (
        ImpactWarning(
            "gold.orders",
            "region",
            (ImpactUse("measure", "gold.sales.region", "sales"),),
            warning["message"],
        ),
    )
    assert old.impact_warnings == ()


def _sequence_run(statuses: list[dict[str, Any]]) -> QueryRun:
    """Build a handle whose status answers are the given bodies, in order.

    Parameters
    ----------
    statuses
        The bodies, one per poll.

    Returns
    -------
    QueryRun
        The handle.
    """
    bodies = iter(statuses)
    return QueryRun(
        _transport(lambda request: httpx.Response(200, json=next(bodies))),
        id="q1",
        environment="dev",
    )


def test_wait_calls_on_update_with_every_polled_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two `QUEUED` answers and one `SUCCEEDED`: three calls, in order, the last before return."""
    monkeypatch.setattr("lakana.resources.queries.time.sleep", lambda seconds: None)
    waiting = {"code": "no_worker", "message": "No worker is running."}
    run = _sequence_run(
        [
            {**_QUEUED_BODY, "waiting_for": waiting},
            {**_QUEUED_BODY, "waiting_for": {"code": "starting", "message": "Soon."}},
            {**_QUEUED_BODY, "status": "SUCCEEDED"},
        ]
    )
    seen: list[tuple[str, str | None]] = []

    def on_update(status: QueryStatus) -> None:
        """Record the status and the code.

        Parameters
        ----------
        status
            The polled status.
        """
        seen.append((status.status, status.waiting_for.code if status.waiting_for else None))

    result = run.wait(on_update=on_update)

    assert result.status == "SUCCEEDED"
    assert seen == [("QUEUED", "no_worker"), ("QUEUED", "starting"), ("SUCCEEDED", None)]


def test_wait_calls_on_update_before_it_raises_for_a_failed_query() -> None:
    """The callback sees the failing status first; the `QueryFailed` follows."""
    run = _sequence_run([{**_QUEUED_BODY, "status": "FAILED", "error_message": "boom"}])
    seen: list[str] = []
    with pytest.raises(QueryFailed, match="boom"):
        run.wait(on_update=lambda status: seen.append(status.status))
    assert seen == ["FAILED"]


def test_an_exception_in_on_update_ends_the_wait() -> None:
    """The callback's exception propagates: the caller's bug is not swallowed."""
    run = _sequence_run([_QUEUED_BODY])

    def on_update(status: QueryStatus) -> None:
        """Refuse every status.

        Parameters
        ----------
        status
            The polled status.

        Raises
        ------
        RuntimeError
            Always.
        """
        raise RuntimeError("display broke")

    with pytest.raises(RuntimeError, match="display broke"):
        run.wait(on_update=on_update)


_MALFORMED_REASONS: list[object] = [
    "a string",
    ["code", "message"],
    7,
    True,
    {},
    {"code": "x"},
    {"message": "m"},
    {"code": "x", "message": None},
    {"code": "x", "message": 5},
    {"code": None, "message": "m"},
    {"code": 3, "message": "m"},
]


@pytest.mark.parametrize("reason", _MALFORMED_REASONS)
def test_a_waiting_for_that_is_not_a_well_formed_object_parses_as_none(reason: object) -> None:
    """A status, a task and a list row with a malformed reason behave as if nothing waits."""
    assert _waiting_for_from_json(reason) is None
    body = {**_QUEUED_BODY, "waiting_for": reason}
    run = QueryRun(
        _transport(lambda request: httpx.Response(200, json=body)), id="q1", environment="dev"
    )
    assert run.status().waiting_for is None


@pytest.mark.parametrize(
    "extra",
    [
        {"upstream": "abc"},
        {"upstream": 5},
        {"upstream": [1, None]},
        {"next_attempt_at": "not a time"},
        {"next_attempt_at": 12},
        {"workers": "two", "ahead": [], "attempt": {}},
    ],
)
def test_optional_fields_of_the_wrong_shape_are_left_out_not_fatal(extra: dict) -> None:
    """The code and message are enough; a malformed optional field is dropped."""
    waiting = _waiting_for_from_json({"code": "x", "message": "m", **extra})
    assert waiting is not None
    assert (waiting.code, waiting.message) == ("x", "m")
    assert waiting.upstream is None
    assert waiting.next_attempt_at is None
    assert waiting.workers is None and waiting.ahead is None and waiting.attempt is None


def test_tables_get_carries_the_numbers_of_the_snapshot() -> None:
    """`Table` holds the snapshot's numbers; an older server sends none."""
    bodies = [
        {
            "last_write_at": "2026-10-11T12:00:00Z",
            "row_count": 3,
            "size_bytes": 2048,
            "file_count": 1,
        },
        {},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": None,
                "schema": [],
                **bodies.pop(0),
            },
        )

    tables = Tables(_transport(handler))
    full, bare = tables.get("dev", "bronze.sales"), tables.get("dev", "bronze.sales")

    assert full.last_write_at == datetime.fromisoformat("2026-10-11T12:00:00+00:00")
    assert (full.row_count, full.size_bytes, full.file_count) == (3, 2048, 1)
    assert (bare.last_write_at, bare.row_count, bare.size_bytes, bare.file_count) == (
        None,
        None,
        None,
        None,
    )


_HEALTH_BODY = {
    "days": 30,
    "last_maintenance": {
        "run_id": "r1",
        "finished_at": "2026-10-11T12:00:00Z",
        "status": "stopped",
        "snapshots_expired": 3,
        "files_deleted": 4,
        "bytes_deleted": 2048,
        "tags_removed": 1,
    },
    "checks": [
        {
            "name": "bronze.sales/unique_id",
            "check": "unique_id",
            "run_id": "r2",
            "outcome": "failed",
            "on_failure": "keep",
            "failing_rows": 2,
            "error": None,
            "rollback_outcome": None,
            "kept": True,
            "not_published": False,
            "finished_at": "2026-10-11T13:00:00Z",
        }
    ],
    "readers": [{"principal": "ada", "read_count": 5, "last_read_at": "2026-10-11T14:00:00Z"}],
}


def test_tables_health_gets_the_health_route_and_parses_it() -> None:
    """`health` GETs `.../tables/{name}/health` with `days` only when given."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_HEALTH_BODY)

    tables = Tables(_transport(handler))
    health = tables.health("dev", "bronze.sales")
    tables.health("dev", "bronze.sales", days=7)

    path = "/api/v1/environments/dev/namespaces/bronze/tables/sales/health"
    assert [(r.method, r.url.path, dict(r.url.params)) for r in seen] == [
        ("GET", path, {}),
        ("GET", path, {"days": "7"}),
    ]
    assert health.days == 30
    assert health.last_maintenance is not None
    assert (health.last_maintenance.status, health.last_maintenance.snapshots_expired) == (
        "stopped",
        3,
    )
    assert health.last_maintenance.finished_at == datetime.fromisoformat(
        "2026-10-11T12:00:00+00:00"
    )
    (check,) = health.checks
    assert (check.check, check.outcome, check.kept, check.not_published) == (
        "unique_id",
        "failed",
        True,
        False,
    )
    assert check.finished_at == datetime.fromisoformat("2026-10-11T13:00:00+00:00")
    assert check.generated is False
    assert health.readers is not None
    assert [(r.principal, r.read_count) for r in health.readers] == [("ada", 5)]


_SIGNAL_BODY = {
    "id": "6f1c0d7e-0000-4000-8000-000000000001",
    "signal": "volume",
    "column": None,
    "state": "fired",
    "effect": "warn",
    "snapshot_id": "4711",
    "observed_at": "2026-11-03T06:00:00+00:00",
    "observed": {"added": 120, "total": 120},
    "band": None,
    "alert": "bronze.sales: volume 120 rows",
    "values_hidden": False,
    "last_fired_at": "2026-11-03T06:00:00+00:00",
    "added_later": 1,
}


def test_tables_health_parses_signals_and_tolerates_their_absence() -> None:
    """`signals` parse into `HealthSignal`; an older server's body has none, so `None`."""
    bodies = [{**_HEALTH_BODY, "signals": [_SIGNAL_BODY]}, _HEALTH_BODY]
    tables = Tables(_transport(lambda request: httpx.Response(200, json=bodies.pop(0))))
    signals = tables.health("dev", "bronze.sales").signals
    assert signals is not None
    (signal,) = signals
    assert (signal.signal, signal.snapshot_id, signal.observed) == (
        "volume",
        "4711",
        {"added": 120, "total": 120},
    )
    assert signal.observed_at == datetime.fromisoformat("2026-11-03T06:00:00+00:00")
    assert signal.last_fired_at == signal.observed_at
    assert tables.health("dev", "bronze.sales").signals is None


def test_tables_health_signals_sends_only_what_is_given_and_iterates() -> None:
    """`health_signals` GETs the history route; `iter_health_signals` follows the cursor."""
    seen: list[httpx.Request] = []
    pages = [
        {"items": [_SIGNAL_BODY], "next_cursor": "c2"},
        {"items": [{**_SIGNAL_BODY, "last_fired_at": None}], "next_cursor": None},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=pages[1 if request.url.params.get("cursor") else 0])

    tables = Tables(_transport(handler))
    page = tables.health_signals("dev", "bronze.sales", signal="volume", limit=5)
    path = "/api/v1/environments/dev/namespaces/bronze/tables/sales/health/signals"
    assert (seen[0].method, seen[0].url.path) == ("GET", path)
    assert dict(seen[0].url.params) == {"signal": "volume", "limit": "5"}
    assert page.next_cursor == "c2" and len(page.items) == 1
    every = list(tables.iter_health_signals("dev", "bronze.sales"))
    assert [s.last_fired_at is None for s in every] == [False, True]
    assert dict(seen[-1].url.params) == {"limit": "100", "cursor": "c2"}


def test_a_health_signal_reads_its_set_back_mark_and_an_older_server_has_none() -> None:
    """`set_back` says a check set the observed snapshot back; a body without it reads `False`."""
    pages = [{"items": [{**_SIGNAL_BODY, "set_back": True}, _SIGNAL_BODY], "next_cursor": None}]
    tables = Tables(_transport(lambda _: httpx.Response(200, json=pages[0])))
    page = tables.health_signals("dev", "bronze.sales")
    assert [s.set_back for s in page.items] == [True, False]


def test_tables_health_reads_the_generated_mark_of_a_check() -> None:
    """A check from the asset's header carries `generated`; an older server's body has none."""
    (check,) = cast("list[dict[str, object]]", _HEALTH_BODY["checks"])
    body = {**_HEALTH_BODY, "checks": [{**check, "generated": True}]}
    health = Tables(_transport(lambda _: httpx.Response(200, json=body))).health(
        "dev", "bronze.sales"
    )
    assert [c.generated for c in health.checks] == [True]


def test_tables_health_with_nothing_to_show() -> None:
    """No maintenance and no right to see readers parse as `None`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"days": 30, "last_maintenance": None, "checks": [], "readers": None}
        )

    health = Tables(_transport(handler)).health("dev", "bronze.sales")

    assert (health.last_maintenance, health.checks, health.readers) == (None, [], None)
    assert health.last_compaction is None


def _failed_task(**extra: object) -> dict[str, object]:
    """Build the body of a task run as the server sends it.

    Parameters
    ----------
    **extra
        Fields to add or replace.

    Returns
    -------
    dict
        The task body.
    """
    return {
        "asset": "gold.daily",
        "status": "failed",
        "attempt": 1,
        "max_attempts": 3,
        "timeout_seconds": 600,
        "next_attempt_at": None,
        "started_at": None,
        "finished_at": None,
        "error_message": "timed out after 600 s",
        "query_run_id": None,
        "rows_written": None,
        **extra,
    }


def _run_body(*tasks: dict[str, object], **extra: object) -> dict[str, object]:
    """Build the body of a run as the server sends it.

    Parameters
    ----------
    *tasks
        Its tasks.
    **extra
        Fields to add or replace.

    Returns
    -------
    dict
        The run body.
    """
    return {
        "id": "r1",
        "environment": "dev",
        "repository": "analytics",
        "project_version_id": "v1",
        "commit_sha": "a" * 40,
        "kind": "full",
        "status": "failed",
        "cancel_requested": False,
        "triggered_by": "admin",
        "run_as": "admin",
        "resumed_from_run_id": None,
        "selection": {},
        "error_message": None,
        "created_at": "2026-10-09T14:00:00+00:00",
        "started_at": None,
        "finished_at": None,
        "tasks": list(tasks),
        **extra,
    }


def test_a_run_task_parses_its_failure_and_a_run_its_failed_task_count() -> None:
    """`failure` is the code, the cause and the next step; `error_message` stays the detail."""
    failure = {"code": "timeout", "cause": "It ran too long.", "next_step": "Make it faster."}
    run = _run_from_json(_run_body(_failed_task(failure=failure), failed_tasks=1))

    (task,) = run.tasks
    assert task.failure == Failure("timeout", "It ran too long.", "Make it faster.")
    assert task.error_message == "timed out after 600 s"
    assert run.failed_tasks == 1


def test_a_failure_names_its_connection_and_exception_when_they_are_text() -> None:
    """`connection` and `error_type` are read when the server sends text, else `None`."""
    base = {"code": "build_failed", "cause": "c", "next_step": "n"}

    named = _failure_from_json({**base, "connection": "crm-db", "error_type": "SourceRefused"})
    odd = _failure_from_json({**base, "connection": 7, "error_type": ["x"]})

    assert named == Failure("build_failed", "c", "n", "crm-db", "SourceRefused")
    assert odd == Failure("build_failed", "c", "n")


def test_a_run_task_without_a_failure_and_a_run_of_an_older_server_default() -> None:
    """A task with no error has none, and an older server sends neither field."""
    run = _run_from_json(_run_body(_failed_task(status="succeeded", error_message=None)))

    assert run.tasks[0].failure is None
    assert run.failed_tasks == 0


@pytest.mark.parametrize(
    "bad",
    [None, "timeout", 3, {"code": "timeout"}, {"code": 1, "cause": "c", "next_step": "n"}],
)
def test_a_failure_that_cannot_be_read_never_fails_the_command(bad: object) -> None:
    """The failure only helps the reader, so a malformed one is no failure at all."""
    assert _failure_from_json(bad) is None


_ORPHANED = {
    "environment": "dev",
    "older_than_days": 30,
    "complete": True,
    "locations": [
        {
            "location": "managed/gold/orders-0123",
            "files": 2,
            "bytes": 10,
            "newest_file_at": "2026-09-01T10:00:00Z",
            "recent": False,
            "deleted": True,
            "files_deleted": 2,
            "bytes_deleted": 10,
            "kept_because": None,
        },
        {
            "location": "managed/gold/fresh-0123",
            "files": 1,
            "bytes": 5,
            "newest_file_at": None,
            "recent": True,
            "deleted": False,
            "files_deleted": 0,
            "bytes_deleted": 0,
            "kept_because": "recent",
        },
    ],
}


def test_environments_orphaned_locations_lists_and_deletes() -> None:
    """The listing GETs with `older_than_days`; the deletion POSTs it in the body."""
    seen: list[tuple[str, str, str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, str(request.url.params), request.content))
        return httpx.Response(200, json=_ORPHANED)

    environments = Environments(_transport(handler))
    listed = environments.orphaned_locations("dev", older_than_days=7)
    deleted = environments.delete_orphaned_locations("dev")

    assert seen == [
        ("GET", "/api/v1/environments/dev/orphaned-locations", "older_than_days=7", b""),
        (
            "POST",
            "/api/v1/environments/dev/orphaned-locations/delete",
            "",
            b'{"older_than_days":30}',
        ),
    ]
    assert listed.environment == "dev" and listed.complete
    first, second = deleted.locations
    assert (first.location, first.files, first.bytes, first.deleted) == (
        "managed/gold/orders-0123",
        2,
        10,
        True,
    )
    assert first.newest_file_at == datetime(2026, 9, 1, 10, tzinfo=UTC)
    assert (second.newest_file_at, second.recent, second.kept_because) == (None, True, "recent")


def test_tables_load_posts_the_stream_with_its_options() -> None:
    """`tables.load` POSTs to `…/load` with `write`, `dry_run`, the pin and the reason."""
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["params"] = request.url.params.multi_items()
        with pyarrow.ipc.open_stream(pa.BufferReader(request.content)) as reader:
            seen["table"] = reader.read_all()
        return httpx.Response(
            200, json={"snapshot_id": "7", "rows": 2, "created": False, "dry_run": False}
        )

    data = pa.table({"id": [1, 2]})
    result = Tables(_transport(handler)).load(
        "dev",
        "bronze.customers",
        data,
        write="append",
        expected_snapshot_id=6,
        break_glass_reason="incident 4: load the export",
    )

    assert seen["method"] == "POST"
    assert seen["path"] == "/api/v1/environments/dev/namespaces/bronze/tables/customers/load"
    assert seen["params"] == [
        ("write", "append"),
        ("dry_run", "false"),
        ("expected_snapshot_id", "6"),
        ("break_glass_reason", "incident 4: load the export"),
    ]
    assert seen["table"].equals(data)
    assert result == LoadResult(snapshot_id="7", rows=2, created=False, dry_run=False)


def test_tables_load_shows_the_servers_bronze_refusal_and_never_retries() -> None:
    """The 422 arrives as `ValidationError` with the server's text; a 409 is not retried."""
    text = (
        "`lakana load` loads into bronze only: load into `bronze.customers` and transform it "
        "into `silver.customers` with an asset."
    )
    calls: list[str] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(422, json={"detail": text})

    with pytest.raises(ValidationError) as caught:
        Tables(_transport(refuse)).load(
            "dev", "silver.customers", pa.table({"id": [1]}), expected_snapshot_id="none"
        )
    assert text in str(caught.value)

    def conflict(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(409, json={"detail": "changed"})

    with pytest.raises(Conflict):
        Tables(_transport(conflict)).load("dev", "bronze.customers", pa.table({"id": [1]}))
    assert len(calls) == 2


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json={"version": "1", "upload_max_bytes": 1024}),
        httpx.Response(200, json={"version": "1"}),
        httpx.Response(200, json={"version": "1", "upload_max_bytes": True}),
        httpx.Response(200, json={"version": "1", "upload_max_bytes": 0}),
        httpx.Response(200, content=b"not json"),
        httpx.Response(404, json={"detail": "no such route"}),
    ],
)
def test_tables_upload_limit_reads_the_info_route_or_says_nothing(answer: httpx.Response) -> None:
    """Only a positive integer counts; an older or odd answer leaves the check to the server."""
    limit = Tables(_transport(lambda request: answer)).upload_limit()

    expected = 1024 if answer.status_code == 200 and b"1024" in answer.content else None
    assert limit == expected


def test_tables_upload_limit_lets_an_unreachable_server_say_so() -> None:
    """A connection failure is not "no limit": it is raised."""

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(LakanaConnectionError):
        Tables(_transport(down)).upload_limit()


# --- Table models and references ---------------------------------------

_MODEL_REFERENCE = {
    "id": "gold.fact_sales/ref_store_id",
    "table": "gold.fact_sales",
    "column": "store_id",
    "target": "gold.dim_store",
    "target_column": "store_id",
    "target_exists": True,
}
_EXPECTED_REFERENCE = ModelReference(
    id="gold.fact_sales/ref_store_id",
    table="gold.fact_sales",
    column="store_id",
    target="gold.dim_store",
    target_column="store_id",
    target_exists=True,
)


def test_a_reference_reads_its_time_and_an_older_server_without_it() -> None:
    assert _model_reference_from_json({**_MODEL_REFERENCE, "at": "ordered_at"}).at == "ordered_at"
    assert _model_reference_from_json(_MODEL_REFERENCE).at is None


_MODEL_TABLE = {
    "name": "fact_sales",
    "namespace": "gold",
    "uuid": "u1",
    "metadata_location": "loc1",
    "schema": [],
    "model": {
        "kind": "fact",
        "grain": "One row per store and day.",
        "key": ["date", "store_id"],
        "key_none": False,
        "references": [_MODEL_REFERENCE],
        "hidden_references": 1,
        "checks": [
            {
                **cast("list[dict[str, object]]", _HEALTH_BODY["checks"])[0],
                "name": "gold.fact_sales/key_unique",
                "check": "key_unique",
                "generated": True,
            }
        ],
    },
}


def test_tables_get_parses_the_model() -> None:
    """`model` carries the header's kind, grain, key, references and generated checks."""
    table = Tables(_transport(lambda _: httpx.Response(200, json=_MODEL_TABLE))).get(
        "dev", "gold.fact_sales"
    )
    assert table.model is not None
    assert (table.model.kind, table.model.grain) == ("fact", "One row per store and day.")
    assert (table.model.key, table.model.key_none) == (("date", "store_id"), False)
    assert table.model.references == (_EXPECTED_REFERENCE,)
    assert table.model.hidden_references == 1
    assert [(c.check, c.generated) for c in table.model.checks] == [("key_unique", True)]


def test_tables_get_reads_no_model_from_an_older_server() -> None:
    body = {k: v for k, v in _MODEL_TABLE.items() if k != "model"}
    table = Tables(_transport(lambda _: httpx.Response(200, json=body))).get(
        "dev", "gold.fact_sales"
    )
    assert table.model is None


def test_model_from_json_reads_measures_and_an_older_server_without_them() -> None:
    base = {
        "kind": "fact",
        "grain": "g",
        "key": [],
        "key_none": True,
        "references": [],
        "hidden_references": 0,
        "checks": [],
    }
    older = _model_from_json(base)
    assert older is not None and older.measures == ()
    model = _model_from_json(
        {
            **base,
            "measures": [
                {
                    "id": "gold.f/measure_a",
                    "column": "a",
                    "aggregation": "sum",
                    "additivity": "semi",
                    "not_over": ["d"],
                    "unit": "count",
                    "currency": None,
                    "label": "A",
                    "description": None,
                }
            ],
        }
    )
    assert model is not None
    assert model.measures == (
        Measure("gold.f/measure_a", "a", "sum", "semi", ("d",), "count", None, "A", None),
    )


def test_tables_list_sends_the_model_kind_and_lang_only_when_given() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"items": [_MODEL_TABLE], "next_cursor": None})

    tables = Tables(_transport(handler))
    tables.list("dev", "gold")
    (fact,) = tables.list("dev", "gold", model_kind="fact")
    tables.list("dev", "gold", model_kind="fact", lang="de")

    assert [dict(r.url.params) for r in seen] == [
        {},
        {"model_kind": "fact"},
        {"model_kind": "fact", "lang": "de"},
    ]
    assert fact.model is not None


def test_tables_references_gets_the_references_route_and_parses_it() -> None:
    seen: list[httpx.Request] = []
    body = {
        "table": "gold.dim_store",
        "outgoing": [],
        "hidden_outgoing": 0,
        "incoming": [_MODEL_REFERENCE],
        "hidden_incoming": 2,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    found = Tables(_transport(handler)).references("dev", "gold.dim_store")

    assert [(r.method, r.url.path) for r in seen] == [
        ("GET", "/api/v1/environments/dev/namespaces/gold/tables/dim_store/references")
    ]
    assert found == TableReferences(
        table="gold.dim_store",
        outgoing=(),
        hidden_outgoing=0,
        incoming=(_EXPECTED_REFERENCE,),
        hidden_incoming=2,
    )


# --- Withheld reference checks -----------------------------------------


def test_withheld_checks_are_counted_and_an_older_server_counts_none() -> None:
    """`hidden_checks` on a task and on table health, `hidden` on a page of checks."""
    run = _run_from_json(_run_body(_failed_task(hidden_checks=2)))
    older = _run_from_json(_run_body(_failed_task()))
    assert (run.tasks[0].hidden_checks, older.tasks[0].hidden_checks) == (2, 0)

    body = {**_HEALTH_BODY, "hidden_checks": 1}
    health = Tables(_transport(lambda _: httpx.Response(200, json=body))).health("dev", "a.b")
    plain = Tables(_transport(lambda _: httpx.Response(200, json=_HEALTH_BODY))).health(
        "dev", "a.b"
    )
    assert (health.hidden_checks, plain.hidden_checks) == (1, 0)

    page = Checks(
        _transport(
            lambda _: httpx.Response(200, json={"items": [], "next_cursor": None, "hidden": 3})
        )
    ).list("dev")
    old = Checks(
        _transport(lambda _: httpx.Response(200, json={"items": [], "next_cursor": None}))
    ).list("dev")
    assert (page.hidden, old.hidden) == (3, 0)


def check_body(check: str) -> dict[str, object]:
    """Build a `CheckResultOut` body of a passed check.

    Parameters
    ----------
    check
        Its short name.

    Returns
    -------
    dict
        The body.
    """
    return {
        "run_id": "r1",
        "task": "silver.a",
        "name": f"silver.a/{check}",
        "check": check,
        "path": f"checks/silver/a/{check}.sql",
        "table": "silver.a",
        "table_id": None,
        "on_failure": "block",
        "outcome": "passed",
        "failing_rows": 0,
        "error": None,
        "checked_snapshot_id": "7",
        "rollback_outcome": None,
        "policy_applied": False,
        "policy_note": None,
        "query_run_id": None,
        "started_at": "2026-10-11T12:00:00+00:00",
        "finished_at": "2026-10-11T12:00:01+00:00",
        "generated": False,
    }


def test_checks_iter_follows_the_cursor_to_the_last_page() -> None:
    seen: list[httpx.Request] = []
    pages: dict[str | None, tuple[str, str | None]] = {None: ("c1", "c2"), "c2": ("c2", None)}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        check, next_cursor = pages[request.url.params.get("cursor")]
        return httpx.Response(200, json={"items": [check_body(check)], "next_cursor": next_cursor})

    found = list(Checks(_transport(handler)).iter("dev", page_size=1))
    assert [c.check for c in found] == ["c1", "c2"]
    assert [r.url.params.get("cursor") for r in seen] == [None, "c2"]


def test_tables_get_sends_lang_and_reads_the_markers() -> None:
    """`get(lang=)` sends `?lang=` and reads every language marker and the coverage."""
    seen: list[httpx.Request] = []
    body = {
        **_MODEL_TABLE,
        "label": "Ventes",
        "label_source": "project",
        "label_language": "fr",
        "description_language": "en",
        "language": "fr",
        "main_language": "en",
        "translations": [{"language": "fr", "translated": 2, "total": 4}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=body)

    table = Tables(_transport(handler)).get("dev", "gold.fact_sales", lang="fr")
    assert dict(seen[0].url.params) == {"lang": "fr"}
    assert (table.label, table.label_language, table.language, table.main_language) == (
        "Ventes",
        "fr",
        "fr",
        "en",
    )
    assert table.translations == (TranslationCoverage("fr", 2, 4),)


def test_tables_get_reads_no_markers_from_an_older_server() -> None:
    """An answer without the language fields reads as main-language `en` with no texts."""
    table = Tables(_transport(lambda _: httpx.Response(200, json=_MODEL_TABLE))).get(
        "dev", "gold.fact_sales"
    )
    assert (table.label, table.label_language, table.translations) == (None, None, ())
    assert table.language == table.main_language == "en"


def test_tables_get_carries_the_health_effects_and_the_keys_naming_no_column() -> None:
    """`Table.health`, `health_missing` and `health_never_judged` parse.

    An older server's body has none of them, and an entry that is not text is left out.
    """
    bodies: list[dict[str, Any]] = [
        {
            "health": {"range.pricee": "off", "range.note": "block", "volume": "block"},
            "health_missing": ["range.pricee"],
            "health_never_judged": {"range.note": "a string column has no range", "x": 1},
        },
        {},
        {"health": ["volume"], "health_missing": "range.pricee", "health_never_judged": ["x"]},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        """Answer with the next body.

        Parameters
        ----------
        request
            The request.

        Returns
        -------
        httpx.Response
            A `TableOut` body.
        """
        return httpx.Response(
            200,
            json={
                "name": "sales",
                "namespace": "bronze",
                "uuid": "u1",
                "metadata_location": None,
                "schema": [],
                **bodies.pop(0),
            },
        )

    tables = Tables(_transport(handler))
    full, bare, odd = (tables.get("dev", "bronze.sales") for _ in range(3))

    assert full.health == {"range.pricee": "off", "range.note": "block", "volume": "block"}
    assert full.health_missing == ("range.pricee",)
    assert full.health_never_judged == {"range.note": "a string column has no range"}
    assert (bare.health, bare.health_missing, bare.health_never_judged) == ({}, (), {})
    assert (odd.health, odd.health_missing, odd.health_never_judged) == ({}, (), {})


def test_a_query_result_counts_the_bytes_it_downloaded() -> None:
    table = pa.table({"id": [1, 2, 3]})
    sink = pa.BufferOutputStream()
    with pyarrow.ipc.new_file(sink, table.schema) as writer:
        writer.write_table(table)
    file_bytes = sink.getvalue().to_pybytes()

    run = QueryRun(
        _transport(lambda request: httpx.Response(200, content=file_bytes)),
        id="q1",
        environment="dev",
    )
    run.result()

    assert _usage.bytes_read() == len(file_bytes)


class _BreakingBody(httpx.SyncByteStream):
    """A response body that sends one piece and then fails, as a dropped connection does."""

    def __iter__(self) -> Iterator[bytes]:
        yield b"a,b\r\n1,2\r\n"
        raise httpx.ReadError("connection reset")


def test_download_streams_the_server_file_and_replaces_atomically(tmp_path: Path) -> None:
    """`download` asks for the format, writes `<path>.part` and replaces the target with it."""
    target = tmp_path / "orders.csv"
    target.write_bytes(b"old")
    seen: list[httpx.Request] = []
    parts_during: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        parts_during.append((tmp_path / "orders.csv.part").exists())
        return httpx.Response(200, content=b"a,b\r\n1,2\r\n")

    run = QueryRun(_transport(handler), id="q1", environment="dev")
    written = run.download(target, format="csv")

    assert written == len(b"a,b\r\n1,2\r\n")
    assert target.read_bytes() == b"a,b\r\n1,2\r\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["orders.csv"]
    assert seen[0].url.path == "/api/v1/environments/dev/queries/q1/result"
    assert dict(seen[0].url.params) == {"format": "csv"}
    assert parts_during == [True]  # the part file is the one being written


def test_download_leaves_no_part_file_when_the_body_breaks(tmp_path: Path) -> None:
    """A body that breaks half way leaves the old file untouched and no `.part` behind."""
    target = tmp_path / "orders.csv"
    target.write_bytes(b"old")
    run = QueryRun(
        _transport(lambda request: httpx.Response(200, stream=_BreakingBody())),
        id="q1",
        environment="dev",
    )

    with pytest.raises(LakanaConnectionError):
        run.download(target, format="csv")

    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["orders.csv"]


def test_write_file_raises_the_servers_422_sentence_for_xlsx() -> None:
    """The refusal's sentence reaches the caller unchanged, and nothing is written."""
    sentence = (
        "This result has 2,000,000 rows; a spreadsheet holds at most 1,048,575 below its "
        "header row. Download it as CSV instead: lakana query result q1 --env dev "
        "--format csv --output-file query-q1.csv"
    )
    run = QueryRun(
        _transport(lambda request: httpx.Response(422, json={"detail": sentence})),
        id="q1",
        environment="dev",
    )
    sink = io.BytesIO()

    with pytest.raises(ValidationError) as caught:
        run.write_file(sink, format="xlsx")

    assert sentence in str(caught.value)
    assert sink.getvalue() == b""


def test_sdk_health_sends_readers_false_only_when_asked() -> None:
    """`health` adds `readers=false` when `readers=False` and nothing otherwise."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={**_HEALTH_BODY, "readers": None})

    tables = Tables(_transport(handler))
    tables.health("dev", "bronze.sales", readers=True)
    health = tables.health("dev", "bronze.sales", days=7, readers=False)
    assert [dict(r.url.params) for r in seen] == [{}, {"days": "7", "readers": "false"}]
    assert health.readers is None


def test_status_reads_the_new_fields() -> None:
    """The origin, SQL, times, result size and error position are parsed; times are aware."""
    body = {
        **_QUEUED_BODY,
        "status": "FAILED",
        "origin": "written",
        "sql": "SELECT 1",
        "created_at": "2026-11-01T10:00:00+00:00",
        "started_at": "2026-11-01T10:00:01+00:00",
        "finished_at": "2026-11-01T10:00:02+00:00",
        "result_rows": 5,
        "result_bytes": 900,
        "error_line": 2,
        "error_column": 7,
    }
    run = QueryRun(
        _transport(lambda request: httpx.Response(200, json=body)), id="q1", environment="dev"
    )
    status = run.status()
    assert status.origin == "written"
    assert status.sql == "SELECT 1"
    assert status.created_at == datetime(2026, 11, 1, 10, 0, 0, tzinfo=UTC)
    assert status.started_at == datetime(2026, 11, 1, 10, 0, 1, tzinfo=UTC)
    assert status.finished_at == datetime(2026, 11, 1, 10, 0, 2, tzinfo=UTC)
    assert (status.result_rows, status.result_bytes) == (5, 900)
    assert (status.error_line, status.error_column) == (2, 7)


def test_status_of_an_older_server_reads_them_as_none() -> None:
    """A server that predates the fields sends none of them; each reads as `None`."""
    run = QueryRun(
        _transport(lambda request: httpx.Response(200, json=_QUEUED_BODY)),
        id="q1",
        environment="dev",
    )
    status = run.status()
    assert status.origin is None
    assert status.sql is None
    assert status.created_at is None
    assert status.started_at is None
    assert status.finished_at is None
    assert status.result_rows is None
    assert status.result_bytes is None
    assert status.error_line is None
    assert status.error_column is None


def test_environments_storage_reads_the_root_the_secret_and_the_option_keys() -> None:
    """`environments.storage` GETs `/storage`; a field it does not know is ignored."""
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(
            200,
            json={
                "root": "s3://corp-lake/dev",
                "secret_ref": "corp-s3",
                "option_keys": ["endpoint", "region"],
                "added_later": 1,
            },
        )

    storage = Environments(_transport(handler)).storage("dev")

    assert seen == [("GET", "/api/v1/environments/dev/storage")]
    assert storage == EnvironmentStorage(
        root="s3://corp-lake/dev", secret_ref="corp-s3", option_keys=("endpoint", "region")
    )
