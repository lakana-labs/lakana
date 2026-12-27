"""Write the reference pages, or check them: the owned directories, the navigation and `main`."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from scripts.reference.cli import render_cli_pages
from scripts.reference.contract import real_snapshots
from scripts.reference.mcp import MCP_PAGE, render_mcp_tools
from scripts.reference.rest import (
    OPENAPI_PAGE,
    REST_INDEX_PAGE,
    REST_REGION,
    render_openapi,
    render_rest_pages,
    rest_index,
)
from scripts.reference.sdk import (
    DOCUMENTED_MODULES,
    SDK_DIR,
    TYPES_MODULE,
    client_resources,
    render_sdk_pages,
    sdk_stem,
)
from scripts.reference.settings import SETTINGS_PAGE, render_settings
from scripts.reference.stored_names import STORED_NAMES_PAGE, render_stored_names
from scripts.reference.text import REGENERATE, ROOT, SITE_PREFIX

OWNED_DIRS: tuple[str, ...] = (
    "docs/site/reference/cli",
    "docs/site/reference/rest",
    "docs/site/reference/sdk",
)
"""Directories only this script writes: a page in them that the code no longer produces goes."""
NAV_REGION = "api-nav"
"""The marked region of ``mkdocs.yml`` that lists the API reference pages."""


def splice_region(text: str, name: str, body: str, *, path: str) -> str:
    """Replace the lines between a region's ``generated:begin`` and ``generated:end`` markers.

    Parameters
    ----------
    text
        The file's text.
    name
        The region's name, as the markers spell it.
    body
        The new lines of the region, unindented; each non-empty line is indented like the
        begin marker.
    path
        The file's repository path, named in the error.

    Returns
    -------
    str
        The text with the region's body replaced.

    Raises
    ------
    ValueError
        When the begin and end markers are not each present exactly once, begin first.
    """
    lines = text.splitlines(keepends=True)
    begins = [i for i, line in enumerate(lines) if f"generated:begin {name}" in line]
    ends = [i for i, line in enumerate(lines) if f"generated:end {name}" in line]
    if len(begins) != 1 or len(ends) != 1 or begins[0] >= ends[0]:
        raise ValueError(
            f"{path}: the markers of the generated region {name} are missing or appear more "
            f"than once, or are not on separate lines, begin before end; restore one "
            f"`generated:begin {name}` and one `generated:end {name}` line"
        )
    begin, end = begins[0], ends[0]
    marker = lines[begin]
    indent = marker[: len(marker) - len(marker.lstrip())]
    spliced = [indent + line if line.strip() else line for line in body.splitlines(keepends=True)]
    return "".join(lines[: begin + 1] + spliced + lines[end:])


def render_api_nav(parts: Sequence[tuple[str, Sequence[str]]]) -> str:
    """Render the navigation of the API reference as unindented YAML.

    Parameters
    ----------
    parts
        Each part's title and its pages, as paths under ``docs/site``.

    Returns
    -------
    str
        One navigation group per part, listing its pages in order.
    """
    out: list[str] = []
    for title, pages in parts:
        out.append(f"- {title}:\n")
        out.extend(f"    - {page}\n" for page in pages)
    return "".join(out)


def real_pages(root: Path = ROOT) -> dict[str, str]:
    """Generate the pages from the real code.

    Parameters
    ----------
    root
        The repository root; ``mkdocs.yml`` is read from it.

    Returns
    -------
    dict of str to str
        The text of each generated file, by repository path, including ``mkdocs.yml`` with its
        ``api-nav`` region written and the contract snapshots in ``docs/contract/``.
    """
    import lakana
    from lakana.cli._exit_codes import EXIT_MEANINGS
    from lakana.cli.app import build_app
    from lakana.client import Client
    from lakana.mcp._tools import TOOLS
    from lakana_core.config import Settings as CoreSettings
    from lakana_core.deprecation import RENAMED_SETTINGS
    from lakana_core.stored_names import STORED_NAMES
    from lakana_server.api.iceberg.router import router as iceberg_router
    from lakana_server.app import ROUTERS
    from lakana_server.settings import Settings as ServerSettings

    cli = render_cli_pages(build_app(), prog="lakana", exit_codes=EXIT_MEANINGS)
    openapi = render_openapi([router for router in ROUTERS if router is not iceberg_router])
    doc = json.loads(openapi)
    rest = render_rest_pages(doc)
    sdk = render_sdk_pages(lakana, Client, "lakana.resources", DOCUMENTED_MODULES, TYPES_MODULE)
    resource_pages = {
        f"{SDK_DIR}/{sdk_stem(resource.cls.__module__)}.md"
        for resource in client_resources(Client, "lakana.resources")
    }
    nav = render_api_nav(
        [
            ("Command line", list(cli)),
            ("REST API", [REST_INDEX_PAGE, *rest]),
            ("Python SDK", [p for p in sdk if p not in resource_pages] + sorted(resource_pages)),
            ("Tools for AI agents", [MCP_PAGE]),
        ]
    )
    rest_index_page = SITE_PREFIX + REST_INDEX_PAGE
    return {
        **{SITE_PREFIX + path: text for path, text in cli.items()},
        SITE_PREFIX + SETTINGS_PAGE: render_settings(
            [("server", ServerSettings), ("worker", CoreSettings)], RENAMED_SETTINGS
        ),
        SITE_PREFIX + STORED_NAMES_PAGE: render_stored_names(STORED_NAMES),
        SITE_PREFIX + MCP_PAGE: render_mcp_tools(TOOLS),
        SITE_PREFIX + OPENAPI_PAGE: openapi,
        rest_index_page: splice_region(
            (root / rest_index_page).read_text(encoding="utf-8"),
            REST_REGION,
            rest_index(doc),
            path=rest_index_page,
        ),
        **{SITE_PREFIX + path: text for path, text in rest.items()},
        **{SITE_PREFIX + path: text for path, text in sdk.items()},
        "mkdocs.yml": splice_region(
            (root / "mkdocs.yml").read_text(encoding="utf-8"), NAV_REGION, nav, path="mkdocs.yml"
        ),
        **real_snapshots(),
    }


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path = ROOT,
    generate: Callable[[], Mapping[str, str]] | None = None,
) -> int:
    """Write the generated files, or check that they are current.

    Besides writing what ``generate`` produces, a Markdown page in one of ``OWNED_DIRS`` that it
    no longer produces is deleted, or, under ``--check``, reported.

    Parameters
    ----------
    argv
        Command-line arguments; ``None`` reads ``sys.argv``.
    root
        The directory the file paths are relative to (the repository root).
    generate
        Produces the files, by repository path; ``None`` generates them from the real code, with
        ``mkdocs.yml`` and the REST index read from ``root``. Replaced in tests.

    Returns
    -------
    int
        0 when the files were written or are current, 1 when ``--check`` finds a stale or
        left-over file.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument(
        "--check",
        action="store_true",
        help="write nothing; fail when a page is stale or left over in a generated directory",
    )
    args = parser.parse_args(argv)
    stale = 0
    pages = (generate or (lambda: real_pages(root)))()
    for relative, text in pages.items():
        path = root / relative
        current = path.read_text(encoding="utf-8") if path.exists() else None
        if args.check:
            if current != text:
                stale += 1
                print(
                    f"{relative} is stale: it differs from what the code produces. "
                    f"Regenerate it with `{REGENERATE}` and commit the result.",
                    file=sys.stderr,
                )
        elif current != text:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            print(f"wrote {relative}")
    for owned in OWNED_DIRS:
        directory = root / owned
        if not directory.is_dir():
            continue
        for page in sorted(directory.rglob("*.md")):
            relative = page.relative_to(root).as_posix()
            if relative in pages:
                continue
            if args.check:
                stale += 1
                print(
                    f"{relative} is left over: the code no longer produces it. "
                    f"Regenerate with `{REGENERATE}` and commit the deletion.",
                    file=sys.stderr,
                )
            else:
                page.unlink()
                print(f"deleted {relative}")
    return 1 if stale else 0
