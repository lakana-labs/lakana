"""The search route of the platform API: tables, columns, texts, runs, principals and terms."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from lakana_core.auth import PrincipalRef
from lakana_core.catalog.search import CatalogSearch, SearchKind
from lakana_server.api.platform.languages import LANG_DESCRIPTION, reader_languages
from lakana_server.api.platform.listing import Paging, get_paging, refuse_old_parameters
from lakana_server.api.platform.schemas import (
    SearchHitOut,
    SearchKindOut,
    SearchKindsOut,
    SearchOut,
)
from lakana_server.api.responses import errors
from lakana_server.api.routing import AuthenticateFirstRoute
from lakana_server.deps import get_catalog_search, get_main_language, get_principal

router = APIRouter(
    route_class=AuthenticateFirstRoute,
    prefix="/api/v1/environments/{env}",
    tags=["search"],
    responses=errors(401),
)


_NO_OFFSET = Depends(
    refuse_old_parameters(
        {"offset": "is gone; continue with `cursor`, the `next_cursor` of the page before."}
    )
)


@router.get(
    "/search",
    response_model=SearchOut,
    responses=errors(403, 404),
    dependencies=[_NO_OFFSET],
)
def search(
    request: Request,
    env: str,
    q: str = Query(description="The text to find; 1 to 200 characters, case-insensitive."),
    kind: SearchKind | None = Query(default=None, description="Only this kind of hit."),
    model_kind: str | None = Query(
        default=None,
        description="Only tables whose asset header declares this kind: fact, dimension, wide, "
        "staging or feature.",
    ),
    paging: Paging = Depends(get_paging),
    lang: str | None = Query(default=None, description=LANG_DESCRIPTION),
    principal: PrincipalRef = Depends(get_principal),
    service: CatalogSearch = Depends(get_catalog_search),
    main_language: str = Depends(get_main_language),
) -> SearchOut:
    """Search an environment.

    Finds tables, columns, runs, jobs, repositories, principals and glossary terms whose names,
    labels or descriptions, a table's declared grain, the label or description of a column's
    declared measure, or a term's synonyms or definition contain `q` (1 to 200 characters,
    case-insensitive; run ids need four characters or more), one page at a time. Texts in a table's
    main language always match; translated texts match in your languages (`lang`, else your
    profile's language, else `Accept-Language`, else the instance's main language), and each hit
    says which language matched. A table or column a term links is also found by the term's name and
    synonyms, with `matched: term` and the term's key in `term`. A table, column or term is one hit,
    however many of its texts match. What the caller may not read is left out of the hits, not
    refused: tables and columns need `READ_TABLE`, runs `READ_ENVIRONMENT`, principals the right to
    list them. Glossary terms need `READ_ENVIRONMENT`. A table or column found by a term's name or
    synonym (`matched: term`) needs `READ_ENVIRONMENT` and the table's `READ_TABLE`. Needs
    `READ_ENVIRONMENT`. Answers 404 when the environment does not exist and 422 for a `q`,
    `model_kind`, `lang` or paging value out of range, and for a `q` with a control, format or
    surrogate character or a line separator (such as NUL). `offset` is refused with 422.

    Parameters
    ----------
    request
        The request, for `Accept-Language`.
    env
        Environment name.
    q
        The text to find in names and descriptions, in run ids (four characters or more), jobs
        and repositories, in principal names, and in terms' names, synonyms and definitions.
        Trimmed, 1 to 200 characters.
    kind
        Only hits of this kind.
    model_kind
        Only tables that declare this kind in their asset header; other hits are left out.
    paging
        The page size, and where in the list the page starts.
    lang
        The language to match translated texts in, any case; see `reader_languages`.
    principal
        The authenticated caller.
    service
        The search service for this request.
    main_language
        The instance's main language, the last language a reader falls back to.

    Returns
    -------
    SearchOut
        The page. A table and its columns appear only with `READ_TABLE` on the table, runs and
        terms only with `READ_ENVIRONMENT`, principals only for a caller who may list them; what
        the caller may not see is left out, not refused.

    Raises
    ------
    lakana_core.errors.ValidationError
        Mapped to 422 by `install_exception_handlers`.
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    languages = reader_languages(request, lang, principal, main_language)
    paging = paging.in_languages(languages)
    page = service.search(
        principal,
        env,
        q,
        kind=kind,
        model_kind=model_kind,
        limit=paging.limit,
        cursor=paging.cursor,
        languages=languages,
    )
    return SearchOut(
        items=[SearchHitOut.model_validate(hit) for hit in page.items],
        next_cursor=paging.next(page.next_cursor),
    )


@router.get("/search/kinds", response_model=SearchKindsOut, responses=errors(403, 404))
def search_kinds(
    request: Request,
    env: str,
    q: str = Query(description="The text to find; 1 to 200 characters, case-insensitive."),
    per_kind: int = Query(default=5, description="Hits per kind, 1 to 20."),
    lang: str | None = Query(default=None, description=LANG_DESCRIPTION),
    paging: Paging = Depends(get_paging),
    principal: PrincipalRef = Depends(get_principal),
    service: CatalogSearch = Depends(get_catalog_search),
    main_language: str = Depends(get_main_language),
) -> SearchKindsOut:
    """Count the hits of each kind and show the first of each.

    Answers every kind (tables, columns, runs, people, terms, in that order) with the number of
    hits the caller may read and the first `per_kind` of them, as `GET …/search` would rank them.
    Counts stop at 100 (`capped`); page one kind with `GET …/search?kind=…`. A kind the
    caller may not search (runs and terms without `READ_ENVIRONMENT`, principals without the
    right to list them) has `searched: false` and no hits; a count counts only what the caller
    may read. Needs no right of its own: each kind is searched for a caller who holds the right
    it needs (`READ_TABLE` on a table for tables and columns, `READ_ENVIRONMENT` for runs and
    terms, the right to list principals for principals). Answers 404 when the environment does
    not exist and 422 for a `q` out of range or with a control, format or surrogate character or a
    line separator (such as NUL), a `per_kind` out of range or an invalid `lang`.

    Parameters
    ----------
    request
        The request, for `Accept-Language`.
    env
        Environment name.
    q
        The text to find; trimmed, 1 to 200 characters.
    per_kind
        Hits of each kind to show, 1 to 20.
    lang
        The language to match translated texts in, any case; see `reader_languages`.
    paging
        The page size, and where in the list the page starts.
    principal
        The authenticated caller.
    service
        The search service for this request.
    main_language
        The instance's main language, the last language a reader falls back to.

    Returns
    -------
    SearchKindsOut
        The five kinds.

    Raises
    ------
    lakana_core.errors.ValidationError
        Mapped to 422 by `install_exception_handlers`.
    lakana_core.errors.NotFoundError
        Mapped to 404 by `install_exception_handlers`.
    """
    languages = reader_languages(request, lang, principal, main_language)
    paging = paging.in_languages(languages)
    found = service.kinds(
        principal,
        env,
        q,
        per_kind=per_kind,
        languages=languages,
    )
    # In the order of the kinds, which their names alone would not give.
    page = paging.cut(list(enumerate(found.kinds)), lambda numbered: (f"{numbered[0]:02}",))
    return SearchKindsOut(
        items=[SearchKindOut.model_validate(group) for _, group in page.items],
        next_cursor=page.next_cursor,
    )
