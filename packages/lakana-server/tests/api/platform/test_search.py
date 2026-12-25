"""The search route: what it finds, in what order, and what a caller may not see."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from lakana_core.catalog.glossary import write_glossary
from lakana_core.models import (
    DeclaredMeasure,
    Environment,
    JobVersion,
    Namespace,
    Principal,
    Repository,
    RepositoryKind,
    Run,
    RunKind,
    RunStatus,
    Table,
)
from tests.conftest import AUTH_HEADER
from tests.server_test_helpers import create_environment, scanned_descriptions

_SEARCH = "/api/v1/environments/dev/search"
_KINDS = "/api/v1/environments/dev/search/kinds"


def _table(client: TestClient, namespace: str, name: str, *columns: str) -> None:
    """Create a table whose columns are all strings but the first.

    Parameters
    ----------
    client
        The test client.
    namespace
        Its namespace.
    name
        Its name.
    *columns
        Its column names.
    """
    created = client.post(
        f"/api/v1/environments/dev/namespaces/{namespace}/tables",
        headers=AUTH_HEADER,
        json={
            "name": name,
            "schema": [
                {"name": c, "type": "long" if i == 0 else "string", "nullable": True}
                for i, c in enumerate(columns)
            ],
        },
    )
    assert created.status_code == 201, created.text


def _person(client: TestClient, name: str, *, table: str | None) -> dict[str, str]:
    """Create a user who may read one table, or the whole environment, and return its headers.

    Parameters
    ----------
    client
        The test client.
    name
        The principal's name.
    table
        The table `silver.<table>` the user may read; the whole environment when `None`.

    Returns
    -------
    dict
        The `Authorization` header.
    """
    client.post("/api/v1/principals", headers=AUTH_HEADER, json={"name": name, "type": "USER"})
    scope = (
        {"kind": "ENVIRONMENT", "environment": "dev"}
        if table is None
        else {"kind": "TABLE", "environment": "dev", "namespace": "silver", "table": table}
    )
    granted = client.post(
        "/api/v1/grants", headers=AUTH_HEADER, json={"principal": name, "role": "VIEWER", **scope}
    )
    assert granted.status_code < 300, granted.text
    issued = client.post(
        f"/api/v1/principals/{name}/tokens", headers=AUTH_HEADER, json={"name": name}
    )
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def _setup(client: TestClient) -> None:
    """Create `dev` with `silver.orders` and `silver.payroll`, each with a description.

    Parameters
    ----------
    client
        The test client.
    """
    create_environment(client)
    _table(client, "silver", "orders", "order_id", "status")
    _table(client, "silver", "payroll", "employee", "salary")
    with Session(client.app.state.engine) as session:
        for row in session.scalars(select(Table)):
            row.description_project = f"About {row.name}: salary and stuff"
        session.commit()


def test_a_search_returns_the_documented_shape_with_tables_before_columns(
    client: TestClient,
) -> None:
    _setup(client)

    response = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "order", "limit": 5})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["next_cursor"] is None
    assert [(h["kind"], h["name"], h["matched"]) for h in body["items"]] == [
        ("table", "silver.orders", "name"),
        ("column", "silver.orders.order_id", "name"),
    ]
    table, column = body["items"]
    assert (table["namespace"], table["table"], table["table_kind"]) == (
        "silver",
        "orders",
        "TABLE",
    )
    assert (column["column"], column["column_type"], column["snippet"]) == (
        "order_id",
        "long",
        None,
    )


def test_a_description_match_carries_a_snippet(client: TestClient) -> None:
    _setup(client)

    hits = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "stuff", "kind": "table"}).json()[
        "items"
    ]

    assert [(h["name"], h["matched"], h["snippet"]) for h in hits] == [
        ("silver.orders", "description", "About orders: salary and stuff"),
        ("silver.payroll", "description", "About payroll: salary and stuff"),
    ]


def test_a_caller_sees_only_what_they_may_read_and_nothing_leaks_through_a_snippet(
    client: TestClient,
) -> None:
    _setup(client)
    alice = _person(client, "alice", table="orders")
    bob = _person(client, "bob", table=None)

    narrow = client.get(_SEARCH, headers=alice, params={"q": "salary"}).json()["items"]
    wide = client.get(_SEARCH, headers=bob, params={"q": "salary"}).json()["items"]

    assert [h["name"] for h in narrow] == ["silver.orders"]
    assert narrow[0]["snippet"] == "About orders: salary and stuff"
    assert [h["name"] for h in wide] == [
        "silver.payroll.salary",
        "silver.orders",
        "silver.payroll",
    ]
    for query in ("payroll", "employee"):
        assert client.get(_SEARCH, headers=alice, params={"q": query}).json()["items"] == []


def test_the_hits_are_paged_by_a_cursor(client: TestClient) -> None:
    _setup(client)

    first = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "o", "limit": 2}).json()
    rest = client.get(
        _SEARCH,
        headers=AUTH_HEADER,
        params={"q": "o", "limit": 2, "cursor": first["next_cursor"]},
    ).json()

    assert len(first["items"]) == 2 and len(rest["items"]) == 2
    assert rest["next_cursor"] is None
    assert {h["name"] for h in first["items"]}.isdisjoint(h["name"] for h in rest["items"])


def test_principals_appear_for_an_admin_and_not_for_a_viewer(client: TestClient) -> None:
    _setup(client)
    bob = _person(client, "bob", table=None)

    admin = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "bob"}).json()["items"]
    viewer = client.get(_SEARCH, headers=bob, params={"q": "bob"}).json()["items"]

    assert [(h["kind"], h["principal"], h["principal_type"]) for h in admin] == [
        ("principal", "bob", "USER")
    ]
    assert viewer == []


def test_a_bad_query_page_or_kind_is_422_with_the_next_step(client: TestClient) -> None:
    _setup(client)

    for params, words in (
        ({"q": "   "}, "between 1 and 200 characters"),
        ({"q": "x" * 201}, "between 1 and 200 characters"),
        ({"q": "o", "limit": 0}, "limit: Input should be greater than or equal to 1"),
        ({"q": "o", "limit": 1001}, "limit: Input should be less than or equal to 1000"),
        ({"q": "o", "cursor": "nonsense"}, "The cursor is not valid"),
        ({"q": "o", "kind": "nope"}, "table"),
        ({}, "q"),
    ):
        response = client.get(_SEARCH, headers=AUTH_HEADER, params=params)
        assert response.status_code == 422, (params, response.text)
        assert words in response.text, (params, response.text)


def test_an_unknown_environment_is_404_and_a_missing_token_is_401(client: TestClient) -> None:
    _setup(client)

    missing = client.get("/api/v1/environments/nope/search", headers=AUTH_HEADER, params={"q": "o"})

    assert missing.status_code == 404, missing.text
    assert "nope" in missing.text
    assert client.get(_SEARCH, params={"q": "o"}).status_code == 401


def _declare(client: TestClient, table: str, kind: str, grain: str) -> None:
    """Write a declared kind and grain on `silver.<table>`, as a deploy does.

    Parameters
    ----------
    client
        The test client.
    table
        The table's name.
    kind
        The declared kind.
    grain
        The declared grain.
    """
    with Session(client.app.state.engine) as session:
        row = session.scalars(select(Table).where(Table.name == table)).one()
        row.model_kind = kind
        row.model_grain = grain
        session.commit()


def test_model_kind_filters_and_each_hit_carries_its_kind(client: TestClient) -> None:
    _setup(client)
    _declare(client, "orders", "dimension", "One row per order.")
    _declare(client, "payroll", "fact", "One row per order line.")

    hits = client.get(
        _SEARCH, headers=AUTH_HEADER, params={"q": "order", "model_kind": "dimension"}
    ).json()["items"]
    assert [(h["name"], h["model_kind"]) for h in hits] == [("silver.orders", "dimension")]
    columns = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "order_id"}).json()["items"]
    assert [h["model_kind"] for h in columns] == [None]
    refused = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "x", "model_kind": "cube"})
    assert refused.status_code == 422


def test_a_grain_of_a_table_the_caller_may_not_read_is_not_found(client: TestClient) -> None:
    _setup(client)
    _declare(client, "payroll", "fact", "One row per secret bonus.")
    alice = _person(client, "alice", table="orders")

    assert client.get(_SEARCH, headers=alice, params={"q": "secret bonus"}).json()["items"] == []
    hits = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "secret bonus"}).json()["items"]
    assert [(h["name"], h["matched"], h["snippet"]) for h in hits] == [
        ("silver.payroll", "grain", "One row per secret bonus.")
    ]


def test_a_measure_label_matches_through_rest_and_only_for_a_reader(client: TestClient) -> None:
    _setup(client)
    with Session(client.app.state.engine) as session:
        payroll = session.scalars(select(Table).where(Table.name == "payroll")).one()
        namespace = session.get(Namespace, payroll.namespace_id)
        assert namespace is not None
        session.add(
            DeclaredMeasure(
                id=uuid.uuid4(),
                environment_id=namespace.environment_id,
                table_id=payroll.id,
                column="salary",
                aggregation="sum",
                additivity="additive",
                not_over=[],
                currency="EUR",
                label="Gross pay",
                description=None,
            )
        )
        session.commit()
    alice = _person(client, "alice", table="orders")

    hits = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "gross pay"}).json()["items"]
    assert [(h["name"], h["matched"], h["snippet"]) for h in hits] == [
        ("silver.payroll.salary", "measure", "Gross pay")
    ]
    assert client.get(_SEARCH, headers=alice, params={"q": "gross pay"}).json()["items"] == []


def _translated(client: TestClient, translations: dict | None = None) -> None:
    """Create `gold.t (id)` labelled `Sales`, in French `Ventes`, as a deploy writes it.

    Parameters
    ----------
    client
        The test client.
    translations
        The asset's `translations`; French `Ventes` when `None`.
    """
    create_environment(client)
    created = client.post(
        "/api/v1/environments/dev/namespaces/gold/tables",
        headers=AUTH_HEADER,
        json={"name": "t", "schema": [{"name": "id", "type": "long", "nullable": False}]},
    )
    assert created.status_code == 201, created.text
    with Session(client.app.state.engine) as session:
        env = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        scanned_descriptions(
            session,
            env,
            {
                "version": 11,
                "main_language": "en",
                "assets": [
                    {
                        "table": "gold.t",
                        "metadata": {
                            "label": "Sales",
                            "translations": translations or {"fr": {"label": "Ventes"}},
                        },
                    }
                ],
            },
        )
        session.commit()


def test_a_label_hit_through_rest_says_its_language(client: TestClient) -> None:
    """`matched: "label"` must be in `SearchHitOut`'s Literal, or this answers 500."""
    _translated(client)
    response = client.get(_SEARCH, params={"q": "ventes", "lang": "fr"}, headers=AUTH_HEADER)
    assert response.status_code == 200, response.text
    (hit,) = response.json()["items"]
    assert (hit["name"], hit["matched"], hit["language"]) == ("gold.t", "label", "fr")
    assert hit["translated"] is True
    plain = client.get(_SEARCH, params={"q": "ventes"}, headers=AUTH_HEADER)
    assert plain.json()["items"] == []
    (english,) = client.get(_SEARCH, params={"q": "sales"}, headers=AUTH_HEADER).json()["items"]
    assert (english["matched"], english["language"], english["translated"]) == (
        "label",
        "en",
        False,
    )


def test_search_reads_the_profile_and_accept_language_like_table_get(client: TestClient) -> None:
    _translated(client)
    by_header = client.get(
        _SEARCH, params={"q": "ventes"}, headers={**AUTH_HEADER, "Accept-Language": "fr-CH"}
    )
    assert [h["language"] for h in by_header.json()["items"]] == ["fr"]
    with Session(client.app.state.engine) as session:
        session.execute(update(Principal).values(language="fr"))
        session.commit()
    by_profile = client.get(_SEARCH, params={"q": "ventes"}, headers=AUTH_HEADER)
    assert [h["language"] for h in by_profile.json()["items"]] == ["fr"]


def test_an_invalid_lang_on_search_is_422_with_the_tag_text(client: TestClient) -> None:
    _translated(client)
    response = client.get(_SEARCH, params={"q": "ventes", "lang": " de_DE "}, headers=AUTH_HEADER)
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "lang: `de_DE` is not a language tag Lakana takes: a language, then optionally a script "
        "and a region (BCP 47), such as en, de, fr-CH or zh-Hant; ask for a language such as de, "
        "or leave lang out"
    )


def test_of_two_accepted_languages_that_match_the_first_is_reported(client: TestClient) -> None:
    _translated(client, {"fr": {"label": "Ventes (fr)"}, "de": {"label": "Ventes (de)"}})
    for header, expected in (("fr, de", "fr"), ("de, fr;q=0.5", "de")):
        response = client.get(
            _SEARCH, params={"q": "ventes"}, headers={**AUTH_HEADER, "Accept-Language": header}
        )
        assert [h["language"] for h in response.json()["items"]] == [expected], header


def test_a_translation_of_a_table_the_caller_may_not_read_matches_nothing(
    client: TestClient,
) -> None:
    _translated(client)
    _table(client, "silver", "orders", "order_id")
    viewer = _person(client, "vic", table="orders")
    hidden = client.get(_SEARCH, params={"q": "ventes", "lang": "fr"}, headers=viewer)
    assert hidden.status_code == 200, hidden.text
    assert hidden.json() == {"items": [], "next_cursor": None}
    shown = client.get(_SEARCH, params={"q": "ventes", "lang": "fr"}, headers=AUTH_HEADER)
    assert [h["name"] for h in shown.json()["items"]] == ["gold.t"]


_TERM = {"definition": "Where an order stands.", "owner": "ops"}

_GLOSSARY = {
    "version": 13,
    "glossary": {
        "order_state": {
            **_TERM,
            "name": "Order state",
            "synonyms": ["fulfilment"],
            "links": {"silver.orders": ["status"]},
        },
        "progress": {
            **_TERM,
            "name": "Progress",
            "synonyms": ["fulfilment stage"],
            "links": {"silver.orders": ["status"], "silver.payroll": []},
        },
    },
}
"""Two terms that link `silver.orders.status`, one of them also `silver.payroll`."""


def _glossary(client: TestClient) -> None:
    """Create the tables of `_setup` and deploy `_GLOSSARY` from the repository `shop`.

    Parameters
    ----------
    client
        The test client.
    """
    _setup(client)
    with Session(client.app.state.engine) as session:
        env = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        shop = Repository(id=uuid.uuid4(), name="shop", kind=RepositoryKind.LOCAL, url="/shop")
        session.add(shop)
        session.flush()
        write_glossary(session, env, shop.id, _GLOSSARY)
        session.commit()


def test_a_nul_in_q_is_422_not_500(client: TestClient) -> None:
    _setup(client)

    for char in ("\x00", "\u202e", "\u2028"):
        response = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": f"ord{char}ers"})
        assert response.status_code == 422, (char, response.text)
        assert "control, format or surrogate" in response.text, (char, response.text)


def test_a_run_hit_through_rest_carries_started_at(client: TestClient) -> None:
    _setup(client)
    with Session(client.app.state.engine) as session:
        env = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        repo = Repository(id=uuid.uuid4(), name="shop", kind=RepositoryKind.LOCAL, url="/shop")
        session.add(repo)
        session.flush()
        version = JobVersion(
            id=uuid.uuid4(),
            repository_id=repo.id,
            environment_id=env,
            commit_sha="a" * 40,
            manifest_json={"version": 5, "assets": [], "edges": []},
            code_uri="file:///x",
            code_sha256="0" * 64,
        )
        session.add(version)
        session.flush()
        for job, started in (
            ("nightly-a", datetime(2026, 11, 3, 4, 5, 6, tzinfo=UTC)),
            ("nightly-b", None),
        ):
            session.add(
                Run(
                    id=uuid.uuid4(),
                    environment_id=env,
                    repository_id=repo.id,
                    job_version_id=version.id,
                    kind=RunKind.FULL,
                    status=RunStatus.SUCCEEDED,
                    selection_json={},
                    job=job,
                    started_at=started,
                )
            )
        session.commit()

    response = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "nightly", "kind": "run"})

    assert response.status_code == 200, response.text
    assert {h["job"]: h["started_at"] for h in response.json()["items"]} == {
        "nightly-a": "2026-11-03T04:05:06Z",
        "nightly-b": None,
    }
    tables = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "orders", "kind": "table"})
    assert tables.json()["items"][0]["started_at"] is None


def _environment_reader(client: TestClient, name: str) -> dict[str, str]:
    """Create a user who may read `dev` itself and no table, and return its headers.

    Parameters
    ----------
    client
        The test client.
    name
        The principal's name.

    Returns
    -------
    dict
        The `Authorization` header.
    """
    client.post("/api/v1/principals", headers=AUTH_HEADER, json={"name": name, "type": "USER"})
    granted = client.post(
        "/api/v1/grants",
        headers=AUTH_HEADER,
        json={
            "principal": name,
            "action": "READ_ENVIRONMENT",
            "kind": "ENVIRONMENT",
            "environment": "dev",
        },
    )
    assert granted.status_code < 300, granted.text
    issued = client.post(
        f"/api/v1/principals/{name}/tokens", headers=AUTH_HEADER, json={"name": name}
    )
    return {"Authorization": f"Bearer {issued.json()['token']}"}


def test_a_term_search_returns_the_documented_shape(client: TestClient) -> None:
    _glossary(client)

    terms = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "fulfilment", "kind": "term"})
    every = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "fulfilment"})

    assert terms.status_code == 200, terms.text
    first = terms.json()["items"][0]
    assert (first["kind"], first["name"], first["matched"], first["term"]) == (
        "term",
        "order_state",
        "synonym",
        "order_state",
    )
    assert (first["repository"], first["snippet"], first["language"]) == (
        "shop",
        "fulfilment",
        None,
    )
    assert [(h["kind"], h["name"], h["matched"], h["term"]) for h in every.json()["items"]] == [
        ("column", "silver.orders.status", "term", "order_state"),
        ("term", "order_state", "synonym", "order_state"),
        ("table", "silver.payroll", "term", "progress"),
        ("term", "progress", "synonym", "progress"),
    ]


def test_a_term_search_without_read_table_hides_the_linked_tables_without_a_trace(
    client: TestClient,
) -> None:
    _glossary(client)
    outsider = _environment_reader(client, "olga")
    viewer = _person(client, "vera", table="orders")

    asked = {"q": "fulfilment", "limit": 1}
    first = client.get(_SEARCH, headers=outsider, params=asked).json()
    last = client.get(
        _SEARCH, headers=outsider, params={**asked, "cursor": first["next_cursor"]}
    ).json()
    pages = [first, last]

    assert [[h["name"] for h in page["items"]] for page in pages] == [
        ["order_state"],
        ["progress"],
    ]
    assert last["next_cursor"] is None
    assert "orders" not in str(pages) and "payroll" not in str(pages)
    whole = client.get(_SEARCH, headers=outsider, params={"q": "fulfilment"}).json()
    term_only = client.get(
        _SEARCH, headers=outsider, params={"q": "fulfilment", "kind": "term"}
    ).json()
    assert whole == term_only
    for kind in ("table", "column"):
        found = client.get(_SEARCH, headers=outsider, params={"q": "fulfilment", "kind": kind})
        assert found.json() == {"items": [], "next_cursor": None}
    assert client.get(_SEARCH, headers=viewer, params={"q": "fulfilment"}).json()["items"] == []


def test_a_word_only_a_definition_holds_finds_the_term(client: TestClient) -> None:
    _glossary(client)

    found = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "stands", "kind": "term"})

    assert found.status_code == 200, found.text
    assert [(h["name"], h["matched"]) for h in found.json()["items"]] == [
        ("order_state", "definition"),
        ("progress", "definition"),
    ]


def test_a_word_only_a_translated_definition_holds_finds_the_term(client: TestClient) -> None:
    _setup(client)
    glossary = {
        "version": 13,
        "glossary": {
            "progress": {
                **_TERM,
                "name": "Progress",
                "translations": {"de": {"definition": "Wie weit eine Bestellung ist."}},
            }
        },
    }
    with Session(client.app.state.engine) as session:
        env = session.scalars(select(Environment.id).where(Environment.name == "dev")).one()
        shop = Repository(id=uuid.uuid4(), name="shop", kind=RepositoryKind.LOCAL, url="/shop")
        session.add(shop)
        session.flush()
        write_glossary(session, env, shop.id, glossary)
        session.commit()

    found = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "bestellung", "lang": "de"})

    assert found.status_code == 200, found.text
    (hit,) = found.json()["items"]
    assert (hit["name"], hit["matched"], hit["language"], hit["translated"]) == (
        "progress",
        "definition",
        "de",
        True,
    )


def test_search_kinds_returns_the_documented_shape(client: TestClient) -> None:
    _setup(client)

    response = client.get(_KINDS, headers=AUTH_HEADER, params={"q": "order", "per_kind": 3})

    assert response.status_code == 200, response.text
    body = response.json()
    assert list(body) == ["items", "next_cursor"]
    assert [(g["kind"], g["searched"], g["count"], g["capped"]) for g in body["items"]] == [
        ("table", True, 1, False),
        ("column", True, 1, False),
        ("run", True, 0, False),
        ("principal", True, 0, False),
        ("term", True, 0, False),
    ]
    assert [h["name"] for h in body["items"][0]["results"]] == ["silver.orders"]
    assert body["items"][1]["results"][0]["column"] == "order_id"
    assert body["items"][1]["results"][0]["started_at"] is None
    assert body["items"][0]["results"][0].keys() == body["items"][1]["results"][0].keys()


def test_search_kinds_counts_only_what_the_caller_may_read(client: TestClient) -> None:
    _setup(client)
    alice = _person(client, "alice", table="orders")

    body = client.get(_KINDS, headers=alice, params={"q": "o"}).json()
    admin = client.get(_KINDS, headers=AUTH_HEADER, params={"q": "o"}).json()

    assert [(g["kind"], g["count"]) for g in body["items"][:2]] == [("table", 1), ("column", 1)]
    assert [(g["kind"], g["count"]) for g in admin["items"][:2]] == [("table", 2), ("column", 2)]
    assert [g["searched"] for g in body["items"]] == [True, True, False, False, False]
    assert "payroll" not in str(body)


def test_search_kinds_bad_values_are_422(client: TestClient) -> None:
    _setup(client)

    for params, words in (
        ({"q": "o", "per_kind": 0}, "per_kind must be between 1 and 20"),
        ({"q": "o", "per_kind": 21}, "per_kind must be between 1 and 20"),
        ({"q": ""}, "between 1 and 200 characters"),
        ({"q": "a\x00b"}, "control, format or surrogate"),
        ({}, "q"),
    ):
        response = client.get(_KINDS, headers=AUTH_HEADER, params=params)
        assert response.status_code == 422, (params, response.text)
        assert words in response.text, (params, response.text)


def test_search_kinds_unknown_environment_is_404(client: TestClient) -> None:
    _setup(client)

    missing = client.get(
        "/api/v1/environments/nope/search/kinds", headers=AUTH_HEADER, params={"q": "o"}
    )

    assert missing.status_code == 404, missing.text
    assert "nope" in missing.text
    assert client.get(_KINDS, params={"q": "o"}).status_code == 401


def test_a_search_with_the_removed_offset_is_refused(client: TestClient) -> None:
    """Ignored, every `offset` would answer the first page again."""
    _setup(client)
    answer = client.get(_SEARCH, headers=AUTH_HEADER, params={"q": "orders", "offset": 100})
    assert answer.status_code == 422
    assert (answer.json()["field"], answer.json()["code"]) == ("offset", "invalid")
    assert "`cursor`" in answer.json()["detail"]
