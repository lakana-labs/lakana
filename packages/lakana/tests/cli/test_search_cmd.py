"""Tests for `lakana search`."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

import httpx
from conftest import FakeApi, invoke, make_state
from typer.testing import Result

from lakana.cli.search import _was_given as was_given

_ROUTE = "/api/v1/environments/dev/search"
_KINDS_ROUTE = "/api/v1/environments/dev/search/kinds"


def _hit(kind: str, name: str, matched: str = "name", **fields: Any) -> dict[str, Any]:  # ruff: ignore[any-type]
    """Build one hit as the server sends it.

    Parameters
    ----------
    kind
        The kind of hit.
    name
        Its display name.
    matched
        The field that matched.
    **fields
        More fields.

    Returns
    -------
    dict
        The JSON object.
    """
    empty = dict.fromkeys(
        (
            "snippet",
            "namespace",
            "table",
            "table_kind",
            "column",
            "column_type",
            "run_id",
            "job",
            "repository",
            "status",
            "principal",
            "principal_type",
        )
    )
    return {"kind": kind, "name": name, "matched": matched, **empty, **fields}


def _plain(text: str) -> str:
    """Return CLI output without ANSI codes or Rich box borders, whitespace collapsed.

    Parameters
    ----------
    text
        Raw stdout or stderr.

    Returns
    -------
    str
        The plain, single-spaced text.
    """
    plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
    for border in "│╭╮╰╯─┃┏┓┗┛━┡┩╇":
        plain = plain.replace(border, " ")
    return re.sub(r"\s+", " ", plain)


def _serve(api: FakeApi, hits: list[dict[str, Any]]) -> None:
    """Answer the search route like a server that has `hits`: `limit` of them, then a cursor.

    Parameters
    ----------
    api
        The fake to add the route to.
    hits
        Every hit of the search.
    """

    def respond(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params.get("cursor", "0"))
        end = start + int(request.url.params["limit"])
        cursor = str(end) if len(hits) > end else None
        return httpx.Response(200, json={"items": hits[start:end], "next_cursor": cursor})

    api.routes["GET", _ROUTE] = respond


def _search(tmp_path: Path, hits: list[dict[str, Any]], *args: str) -> tuple[FakeApi, Result]:
    """Run `lakana search` against a canned answer.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    hits
        Every hit of the search.
    *args
        Arguments for the command.

    Returns
    -------
    tuple
        The fake API and the result.
    """
    api = FakeApi()
    _serve(api, hits)
    return api, invoke(make_state(tmp_path, api), "search", *args, "--env", "dev")


def _page(*results: dict[str, Any], has_more: bool = False) -> list[dict[str, Any]]:
    """List the hits of a search.

    Parameters
    ----------
    *results
        The hits.
    has_more
        Whether many more follow the given ones.

    Returns
    -------
    list
        The hits.
    """
    return [*results, *[_hit("column", f"silver.more.c{n}") for n in range(100 * has_more)]]


def test_search_lists_each_kind_with_what_matched(tmp_path: Path) -> None:
    body = _page(
        _hit("table", "silver.orders", "description", snippet="Purchases by customers"),
        _hit("column", "silver.orders.status", column_type="string"),
        _hit("run", "r-1", "job", run_id="r-1", job="nightly", repository="analytics"),
        _hit("principal", "etl-bot", principal="etl-bot"),
    )

    api, result = _search(tmp_path, body, "order")

    assert result.exit_code == 0, result.stderr
    request = api.requests[-1]
    assert request.url.params["q"] == "order"
    assert request.url.params["limit"] == "20"
    assert "kind" not in request.url.params
    plain = _plain(result.stdout)
    for text in (
        "silver.orders",
        "description",
        "Purchases by customers",
        "silver.orders.status",
        "nightly",
        "etl-bot",
    ):
        assert text in plain


def test_search_sends_kind_and_limit(tmp_path: Path) -> None:
    api, result = _search(tmp_path, _page(), "x", "--kind", "column", "--limit", "5")

    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[-1].url.params) == {
        "q": "x",
        "kind": "column",
        "limit": "5",
    }


def test_search_with_no_hits_says_so_and_how_to_widen_it(tmp_path: Path) -> None:
    _, result = _search(tmp_path, _page(), "zzz")

    assert result.exit_code == 0, result.stderr
    plain = _plain(result.stdout)
    assert "No match for 'zzz'" in plain
    assert "table names, column names" in plain


def test_search_names_the_next_page_exactly_when_more_hits_follow(tmp_path: Path) -> None:
    _, result = _search(
        tmp_path,
        [_hit("table", f"silver.t{n}") for n in range(16)],
        "my text",
        "--kind",
        "column",
        "--limit",
        "5",
        "--offset",
        "10",
    )

    assert (
        "More results: lakana search 'my text' --kind column --limit 5 --cursor 15 --env dev"
        in (_plain(result.stdout))
    )


def test_search_hint_for_text_that_starts_with_a_dash_runs_and_asks_the_same_question(
    tmp_path: Path,
) -> None:
    body = _page(_hit("table", "silver.orders"), has_more=True)
    api = FakeApi()
    _serve(api, body)
    first = invoke(make_state(tmp_path, api), "search", "--env", "dev", "--", "-x")
    assert first.exit_code == 0, first.stderr
    argv = shlex.split(_plain(first.stdout).split("More results: ")[1].strip())
    assert argv[0] == "lakana" and "--" in argv

    api = FakeApi()
    _serve(api, body)
    again = invoke(make_state(tmp_path, api), *argv[1:])

    assert again.exit_code == 0, again.stderr
    assert api.requests[-1].url.params["q"] == "-x"
    assert api.requests[-1].url.params["cursor"] == "20"


def test_search_keeps_the_default_limit_out_of_the_hint(tmp_path: Path) -> None:
    _, result = _search(tmp_path, _page(_hit("table", "silver.orders"), has_more=True), "o")

    assert "More results: lakana search o --cursor 20 --env dev" in _plain(result.stdout)


def test_search_gives_no_hint_when_nothing_follows(tmp_path: Path) -> None:
    _, result = _search(tmp_path, _page(_hit("table", "silver.orders")), "o")

    assert "More results" not in _plain(result.stdout)


def test_search_skips_the_offset_and_refuses_a_negative_one(tmp_path: Path) -> None:
    """`--offset` is the client's: it reads up to the last hit wanted and leaves the first out."""
    hits = [_hit("table", f"silver.t{n:02}") for n in range(43)]
    _, result = _search(tmp_path, hits, "x", "--offset", "40", "--limit", "2")
    assert "silver.t40" in result.stdout and "silver.t41" in result.stdout
    assert "silver.t39" not in result.stdout and "silver.t42" not in result.stdout
    assert "--limit 2 --cursor 42" in _plain(result.stdout)

    _, following = _search(tmp_path, hits, "x", "--cursor", "42")
    assert "silver.t42" in following.stdout and "silver.t41" not in following.stdout

    refused = invoke(make_state(tmp_path, FakeApi()), "search", "x", "--offset", "-1")
    both = invoke(make_state(tmp_path, FakeApi()), "search", "x", "--offset", "1", "--cursor", "2")
    assert (result.exit_code, refused.exit_code, both.exit_code) == (0, 2, 2)


def test_search_refuses_a_limit_outside_the_range(tmp_path: Path) -> None:
    api = FakeApi()
    state = make_state(tmp_path, api)

    for args in (("x", "--limit", "0"), ("x", "--limit", "1001")):
        result = invoke(state, "search", *args, "--env", "dev")
        assert result.exit_code == 2, args
    assert api.requests == []


def test_search_as_json_gives_the_whole_page(tmp_path: Path) -> None:
    api = FakeApi()
    _serve(api, _page(_hit("table", "silver.orders"), has_more=True))

    result = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "search",
        "order",
        "--limit",
        "1",
        "--env",
        "dev",
    )

    body = json.loads(result.stdout)
    assert set(body) == {"items", "next_cursor"} and body["next_cursor"] == "1"
    assert "More results: lakana search order --limit 1 --cursor 1" in result.stderr
    assert [(h["kind"], h["name"]) for h in body["items"]] == [("table", "silver.orders")]


def test_search_shows_a_tables_kind_after_its_name_and_sends_model_kind(tmp_path: Path) -> None:
    body = _page(
        _hit("table", "gold.dim_store", model_kind="dimension", table_kind="TABLE"),
        _hit("table", "gold.plain", table_kind="TABLE"),
    )

    api, result = _search(tmp_path, body, "store", "--model-kind", "dimension")

    assert result.exit_code == 0, result.stderr
    assert api.requests[-1].url.params["model_kind"] == "dimension"
    plain = _plain(result.stdout)
    assert "gold.dim_store [dimension]" in plain
    assert "gold.plain [" not in plain


def test_search_without_model_kind_sends_none_and_the_hint_keeps_it(tmp_path: Path) -> None:
    api, _ = _search(tmp_path, _page(), "x")
    assert "model_kind" not in api.requests[-1].url.params
    _, result = _search(
        tmp_path, _page(_hit("table", "a.b"), has_more=True), "x", "--model-kind", "fact"
    )
    assert "--model-kind fact" in _plain(result.stdout)


def test_search_sends_lang_and_shows_which_language_matched(tmp_path: Path) -> None:
    body = _page(
        _hit("table", "gold.sales", "label", snippet="Ventes", language="fr", translated=True),
        _hit("table", "gold.orders"),
        has_more=True,
    )

    api, result = _search(tmp_path, body, "ventes", "--lang", "fr")

    assert result.exit_code == 0, result.stderr
    assert api.requests[-1].url.params["lang"] == "fr"
    plain = _plain(result.stdout)
    assert "label [fr]" in plain
    assert "name [" not in plain
    assert "--lang fr" in plain.split("More results:")[1]
    api, _ = _search(tmp_path, _page(), "x")
    assert "lang" not in api.requests[-1].url.params


def test_search_shows_no_language_for_a_text_in_the_tables_main_language(tmp_path: Path) -> None:
    body = _page(
        _hit(
            "table",
            "gold.fact_sales",
            "grain",
            snippet="One row per store, product and calendar day.",
            language="en",
            translated=False,
        )
    )

    _, result = _search(tmp_path, body, "calendar")

    plain = _plain(result.stdout)
    assert "grain [" not in plain and " grain " in plain
    assert "One row per store, product and calendar day." in plain


def test_search_shows_the_language_of_a_translated_text(tmp_path: Path) -> None:
    body = _page(
        _hit("column", "gold.sales.store_id", "label", language="fr", translated=True),
        _hit("table", "gold.sales", "label", language="en"),
    )

    _, result = _search(tmp_path, body, "magasin", "--lang", "fr")

    plain = _plain(result.stdout)
    assert plain.count("label [fr]") == 1
    assert "label [en]" not in plain


def test_search_shows_a_term_hit_with_its_repository(tmp_path: Path) -> None:
    term = _hit(
        "term",
        "order_state",
        "synonym",
        snippet="fulfilment",
        term="order_state",
        repository="shop",
    )
    found = _hit(
        "column",
        "silver.orders.status",
        "term",
        snippet="fulfilment",
        column_type="string",
        term="order_state",
    )

    _, result = _search(tmp_path, _page(found, term), "fulfilment")
    api = FakeApi()
    _serve(api, _page(found, term))
    as_json = invoke(
        make_state(tmp_path, api), "--output", "json", "search", "fulfilment", "--env", "dev"
    )

    assert result.exit_code == 0, result.stderr
    plain = _plain(result.stdout)
    assert "term order_state synonym shop fulfilment" in plain
    assert "column silver.orders.status term (order_state) string fulfilment" in plain
    assert [h["term"] for h in json.loads(as_json.stdout)["items"]] == ["order_state"] * 2


def test_search_kind_term_is_sent(tmp_path: Path) -> None:
    api, result = _search(tmp_path, _page(), "x", "--kind", "term")

    assert result.exit_code == 0, result.stderr
    assert api.requests[-1].url.params["kind"] == "term"
    assert "glossary terms and their synonyms" in _plain(result.stdout)


def _group(
    kind: str,
    *results: dict[str, Any],
    count: int | None = None,
    capped: bool = False,
    searched: bool = True,
) -> dict[str, Any]:
    """Build one kind's group as the server sends it.

    Parameters
    ----------
    kind
        The kind.
    *results
        Its first hits.
    count
        Its count; the number of hits by default.
    capped
        Whether more than 100 matched.
    searched
        Whether the caller may find the kind.

    Returns
    -------
    dict
        The JSON object.
    """
    return {
        "kind": kind,
        "searched": searched,
        "count": len(results) if count is None else count,
        "capped": capped,
        "results": list(results),
    }


def _kinds(tmp_path: Path, groups: list[dict[str, Any]], *args: str) -> tuple[FakeApi, Result]:
    """Run `lakana search --by-kind` against a canned answer.

    Parameters
    ----------
    tmp_path
        Pytest's per-test directory.
    groups
        The kinds the route answers.
    *args
        Arguments for the command.

    Returns
    -------
    tuple
        The fake API and the result.
    """
    api = FakeApi()
    api.on("GET", _KINDS_ROUTE, json={"items": groups, "next_cursor": None})
    return api, invoke(make_state(tmp_path, api), "search", *args, "--by-kind", "--env", "dev")


def _all_kinds() -> list[dict[str, Any]]:
    """Build an answer with hits of tables, columns and terms, and runs not searched.

    Returns
    -------
    list of dict
        The five groups.
    """
    return [
        _group("table", _hit("table", "silver.orders", model_kind="fact"), count=2),
        _group("column", _hit("column", "silver.orders.order_id"), count=7),
        _group("run", searched=False),
        _group("principal", searched=False),
        _group("term", count=0),
    ]


def test_search_by_kind_counts_each_kind_and_names_the_next_command(tmp_path: Path) -> None:
    api, result = _kinds(tmp_path, _all_kinds(), "my text")

    assert result.exit_code == 0, result.stderr
    assert dict(api.requests[-1].url.params) == {"q": "my text", "per_kind": "5", "limit": "1000"}
    plain = _plain(result.stdout)
    assert "table 2 silver.orders [fact]" in plain
    assert "column 7 silver.orders.order_id" in plain
    assert "run" not in plain.replace("order", "")
    assert "term" not in plain.split("One kind")[0]
    assert "One kind: lakana search 'my text' --kind KIND --env dev" in plain


def test_search_by_kind_writes_100_plus_when_capped(tmp_path: Path) -> None:
    groups = [_group("column", _hit("column", "silver.orders.order_id"), count=100, capped=True)]

    _, result = _kinds(tmp_path, groups, "order")

    assert result.exit_code == 0, result.stderr
    assert "column 100+ silver.orders.order_id" in _plain(result.stdout)


def test_search_by_kind_with_nothing_found_says_so(tmp_path: Path) -> None:
    _, result = _kinds(tmp_path, [_group("table"), _group("run", searched=False)], "zzz")

    assert result.exit_code == 0, result.stderr
    assert "No match for 'zzz'" in _plain(result.stdout)
    assert "One kind" not in result.stdout


def test_search_by_kind_hint_for_text_that_starts_with_a_dash(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _KINDS_ROUTE, json={"items": _all_kinds(), "next_cursor": None})

    result = invoke(
        make_state(tmp_path, api),
        *("search", "--lang", "de", "--by-kind", "--env", "dev", "--", "-x y"),
    )

    assert "One kind: lakana search --lang de --kind KIND --env dev -- '-x y'" in _plain(
        result.stdout
    )
    assert _plain(result.stdout).count("--lang de") == 1


def test_search_by_kind_refuses_kind_and_paging(tmp_path: Path) -> None:
    for option in (
        ("--kind", "table"),
        ("--model-kind", "fact"),
        ("--offset", "5"),
        ("--limit", "5"),
        ("--cursor", "5"),
    ):
        api, result = _kinds(tmp_path, _all_kinds(), "x", *option)

        assert result.exit_code == 2, (option, result.stdout)
        assert (
            "--by-kind counts every kind; leave out --kind, --model-kind, --limit, --offset and "
            "--cursor." in (_plain(result.stderr))
        )
        assert api.requests == []


def test_search_by_kind_json_emits_every_kind(tmp_path: Path) -> None:
    api = FakeApi()
    api.on("GET", _KINDS_ROUTE, json={"items": _all_kinds(), "next_cursor": None})

    result = invoke(
        make_state(tmp_path, api),
        "--output",
        "json",
        "search",
        "order",
        "--by-kind",
        "--env",
        "dev",
    )

    body = json.loads(result.stdout)
    assert [(g["kind"], g["searched"], g["count"]) for g in body["items"]] == [
        ("table", True, 2),
        ("column", True, 7),
        ("run", False, 0),
        ("principal", False, 0),
        ("term", True, 0),
    ]
    assert body["items"][0]["results"][0]["name"] == "silver.orders"


def test_a_value_from_a_default_map_is_not_a_given_option() -> None:
    class _Source:
        def __init__(self, name: str) -> None:
            """Name a source.

            Parameters
            ----------
            name
                The source's name.
            """
            self.name = name

    class _Ctx:
        def get_parameter_source(self, name: str) -> _Source | None:
            """Give the source of a parameter.

            Parameters
            ----------
            name
                The parameter.

            Returns
            -------
            _Source or None
                Its source.
            """
            return {
                "a": _Source("COMMANDLINE"),
                "b": _Source("ENVIRONMENT"),
                "c": _Source("DEFAULT"),
                "d": _Source("DEFAULT_MAP"),
            }.get(name)

    ctx: Any = _Ctx()
    assert [was_given(ctx, n) for n in "abcde"] == [True, True, False, False, False]
