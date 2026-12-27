"""Tests for the generator of the CLI, settings, OpenAPI, REST and Python SDK references."""

import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

import pytest
import typer
from fastapi import APIRouter
from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from lakana.cli._deprecation import deprecated_command, deprecated_group, renamed_options
from lakana_core.deprecation import RenamedSetting
from lakana_core.stored_names import StoredName
from scripts import generate_reference
from scripts.reference.cli import CLI_PAGE, render_cli_pages
from scripts.reference.rest import OPENAPI_PAGE, render_openapi
from scripts.reference.settings import SETTINGS_PAGE, render_settings
from scripts.reference.site import main, real_pages, render_api_nav, splice_region
from scripts.reference.stored_names import STORED_NAMES_PAGE, render_stored_names
from scripts.reference.text import SITE_PREFIX, docstring_parameters, paragraphs, title_from_slug


def _fixture_app(*, extra: bool = False) -> typer.Typer:
    """Build a tiny Typer app.

    Parameters
    ----------
    extra
        Whether to add a second command.

    Returns
    -------
    typer.Typer
        An app with one command, one group with sub-commands, and hidden commands.
    """
    app = typer.Typer(help="The tiny tool.", add_completion=False)
    group = typer.Typer(help="Manage things.", no_args_is_help=True)

    @app.command()
    def hello(
        name: str = typer.Argument(..., help="Who to greet."),
        times: int = typer.Option(2, "--times", help="How often."),
        loud: bool = typer.Option(False, "--loud", help="Shout."),
        mode: Literal["a", "b"] = typer.Option("a", help="Which mode."),
        low: int = typer.Option(3, min=1, max=5),
        floor: int = typer.Option(3, min=2),
        ceiling: int = typer.Option(3, max=9),
        many: Annotated[list[str] | None, typer.Option(help="Repeat me.")] = None,
        rate: float = typer.Option(1.5, help="A number."),
        upload: Annotated[typer.FileText | None, typer.Option(help="A file to read.")] = None,
    ) -> None:
        """Greet someone.

            An indented line.

        A second paragraph | with a pipe.
        """

    @app.command(hidden=True)
    def secret_one() -> None:
        """Never listed."""

    @group.command("bare")
    def bare() -> None:
        pass

    @group.command("make")
    def make() -> None:
        """Make a thing."""

    @group.command("secret-two", hidden=True)
    def secret_two() -> None:
        """Never listed either."""

    app.add_typer(group, name="thing")
    if extra:

        @app.command()
        def goodbye() -> None:
            """Say goodbye."""

    return app


class _Inner(BaseModel):
    """Inner limits.

    Parameters
    ----------
    size
        How big, in bytes.
        Over two lines.
    token, other
        Shared text.

        After a blank line.

    Returns
    -------
    nothing
        Not a parameter.
    """

    size: int = Field(default=5, gt=0)
    token: SecretStr | None = None
    other: str = "x"
    key: SecretStr = SecretStr("hidden-default")


class _Settings(BaseSettings):
    """Tiny settings.

    Parameters
    ----------
    inner
        The inner group.
    flag
        Whether to do it.
    """

    model_config = SettingsConfigDict(env_prefix="TINY_", env_nested_delimiter="__")
    inner: _Inner = _Inner()
    flag: bool = True
    where: Literal["x", "y"] = "x"
    names: list[str] = []
    wait: float = 2.0
    options: dict[str, str] = {}
    required: str


def test_the_cli_page_lists_commands_options_and_help_in_order() -> None:
    """Every visible command appears with its arguments and options."""
    page = "\n".join(render_cli_pages(_fixture_app(), prog="tiny").values())
    assert "tiny hello" in page
    assert "Greet someone." in page
    assert "Who to greet." in page
    assert "`--times`" in page
    assert "`--loud`" in page
    assert "tiny thing make" in page
    assert page.index("tiny hello") < page.index("tiny thing make")
    assert "secret-one" not in page
    assert "secret-two" not in page
    assert "A second paragraph | with a pipe." in page
    assert "\n\nAn indented line.\n\n" in page
    assert "whole number, 1 to 5" in page
    assert "whole number, 2 or more" in page
    assert "whole number, 9 or less" in page
    assert "Repeat me." in page
    assert "| `--many` | text, repeatable | none |" in page
    assert "| `--upload` | file |" in page
    assert "`HELLO" not in page


def test_the_cli_reference_lists_deprecated_spellings() -> None:
    """An old command or option is hidden, but its page says it still works and what replaces it."""
    since = date(2026, 12, 7)
    app = typer.Typer(add_completion=False)
    group = typer.Typer(help="Manage things.")

    def create(
        name: str = typer.Argument(..., help="The name."),
        title: str | None = typer.Option(None, "--title", help="The title."),
    ) -> None:
        """Create a thing."""

    def ping() -> None:
        """Ask the server."""

    names = renamed_options({"--caption": "--title"}, since=since)
    group.command("create", cls=names)(create)
    deprecated_command(group, "add", create, since=since, instead="thing create")
    app.command("ping")(ping)
    deprecated_command(app, "hello", ping, since=since, instead="ping", removed_in="2.0.0")
    app.add_typer(group, name="thing")
    deprecated_group(app, "things", group, since=since, instead="thing")

    pages = render_cli_pages(app, prog="tiny")
    thing = pages["reference/cli/tiny-thing.md"]
    assert (
        "Deprecated spellings, which still work until they are removed:\n\n"
        "| Spelling | Deprecated since | Removed in | Use instead |\n|---|---|---|---|\n"
        "| `tiny thing add` | 2026-12-07 | 1.0.0 | `tiny thing create` |\n"
    ) in thing
    assert "| `tiny thing create --caption` | 2026-12-07 | 1.0.0 | `--title` |\n" in thing
    assert "### `tiny thing add`" not in thing and "| `--caption` |" not in thing
    commands = pages["reference/cli/commands.md"]
    assert "| `tiny hello` | 2026-12-07 | 2.0.0 | `tiny ping` |\n" in commands
    assert "| `tiny things` | 2026-12-07 | 1.0.0 | `tiny thing` |\n" in commands
    assert "Deprecated spellings" not in pages[CLI_PAGE]
    assert "reference/cli/tiny-things.md" not in pages


def test_a_command_added_to_the_app_shows_up() -> None:
    """The pages follow the code."""
    assert "goodbye" not in "\n".join(render_cli_pages(_fixture_app(), prog="tiny").values())
    pages = render_cli_pages(_fixture_app(extra=True), prog="tiny")
    assert "tiny goodbye" in pages["reference/cli/commands.md"]
    assert "`goodbye`" in pages["reference/cli.md"]


def test_the_cli_pages_are_an_index_a_commands_page_and_one_page_per_group() -> None:
    """The index, the top-level commands, then each group on its own page, in the app's order."""
    pages = render_cli_pages(_fixture_app(), prog="tiny")
    assert list(pages) == [
        "reference/cli.md",
        "reference/cli/commands.md",
        "reference/cli/tiny-thing.md",
    ]
    assert pages["reference/cli/tiny-thing.md"].startswith("# `tiny thing`\n")
    assert "\n## `tiny thing make`\n" in pages["reference/cli/tiny-thing.md"]
    assert "\n## `tiny hello`\n" in pages["reference/cli/commands.md"]
    assert "## Options for every command" in pages["reference/cli.md"]


def test_the_cli_index_links_every_command_page() -> None:
    """A reader arriving at the index through an old deep link finds the page that has it."""
    pages = render_cli_pages(_fixture_app(), prog="tiny")
    for path in pages:
        if path != "reference/cli.md":
            assert f"]({path.removeprefix('reference/')})" in pages["reference/cli.md"]
    # a group's line is its help's first sentence
    assert "Manage things." in pages["reference/cli.md"]


def test_every_cli_page_says_it_is_generated() -> None:
    """No page of the split reference looks hand-written."""
    for page in render_cli_pages(_fixture_app(), prog="tiny").values():
        assert "<!-- Generated by scripts/generate_reference.py" in page


def test_a_group_line_is_the_first_sentence_of_its_help_or_nothing() -> None:
    """Only a group's first sentence goes on the index; a group without help gets none."""
    app = typer.Typer(add_completion=False)
    many = typer.Typer(help="One thing. Then\n    another.\n\nMore.")
    plain = typer.Typer(help="No full stop here")
    silent = typer.Typer()
    hidden = typer.Typer(help="Never listed.")
    for sub in (many, plain, silent, hidden):

        @sub.command()
        def go() -> None:
            """Go."""

    app.add_typer(many, name="many")
    app.add_typer(plain, name="plain")
    app.add_typer(silent, name="silent")
    app.add_typer(hidden, name="hidden", hidden=True)
    index = render_cli_pages(app, prog="tiny")["reference/cli.md"]
    assert "- [`tiny many`](cli/tiny-many.md): One thing.\n" in index
    assert "- [`tiny plain`](cli/tiny-plain.md): No full stop here\n" in index
    assert "- [`tiny silent`](cli/tiny-silent.md)\n" in index
    assert "hidden" not in index
    assert "- [Top-level commands](cli/commands.md)\n" in index


def test_the_index_lists_what_each_exit_code_means() -> None:
    pages = render_cli_pages(_fixture_app(), prog="tiny", exit_codes={0: "Good.", 7: "`Bad`."})
    assert (
        "## Exit codes\n\n| Code | Meaning |\n|---|---|\n| 0 | Good. |\n| 7 | `Bad`. |\n"
        in (pages["reference/cli.md"])
    )
    assert "Exit codes" not in render_cli_pages(_fixture_app(), prog="tiny")["reference/cli.md"]


def test_a_group_page_is_named_after_the_command_so_it_never_takes_a_reserved_name() -> None:
    """Groups called ``index`` or ``commands`` cannot clash with the index or the commands page."""
    app = typer.Typer(add_completion=False)
    for name in ("index", "commands"):
        sub = typer.Typer(help=f"The {name} group.")

        @sub.command()
        def go() -> None:
            """Go."""

        app.add_typer(sub, name=name)
    paths = list(render_cli_pages(app, prog="lakana"))
    assert paths == [
        "reference/cli.md",
        "reference/cli/commands.md",
        "reference/cli/lakana-index.md",
        "reference/cli/lakana-commands.md",
    ]
    assert len(set(paths)) == len(paths)
    assert "reference/cli/index.md" not in paths


def test_no_cli_page_has_fenced_or_indented_code() -> None:
    """The block checker cannot judge generated code blocks, so there are none."""
    for page in render_cli_pages(_fixture_app(), prog="tiny").values():
        assert "```" not in page
        assert not any(line.startswith("    ") for line in page.splitlines())


def test_title_from_slug() -> None:
    """Words split at hyphens and underscores, the first capitalised, acronyms in capitals."""
    assert title_from_slug("ci-trust-rules") == "CI trust rules"
    assert title_from_slug("audit_events") == "Audit events"
    assert title_from_slug("sql") == "SQL"
    assert title_from_slug("ml") == "ML"
    assert title_from_slug("ab-compare") == "A/B compare"


def test_the_settings_page_lists_every_variable_with_type_default_and_text() -> None:
    """Nested fields get the prefix and the double underscore."""
    page = render_settings([("worker", _Settings)])
    assert "`TINY_INNER__SIZE`" in page
    assert "How big, in bytes. Over two lines." in page
    assert "above 0" in page
    assert "`TINY_INNER__TOKEN`" in page
    assert "Shared text." in page
    assert "`TINY_FLAG`" in page
    assert "Whether to do it." in page
    assert "`x`, `y`" in page
    assert "not set" in page
    assert "hidden-default" not in page
    assert "| list | empty |" in page
    assert "| mapping |" in page
    assert "| number | `2` |" in page
    assert "| text | required |" in page


def test_a_renamed_setting_names_its_old_name_under_the_new() -> None:
    renamed = [RenamedSetting("TINY_OLD_FLAG", "TINY_FLAG", date(2026, 12, 7))]
    page = render_settings([("worker", _Settings)], renamed)
    assert (
        "Whether to do it. Its old name `TINY_OLD_FLAG` is still read; it is deprecated since"
        " 2026-12-07 and removed in 1.0.0. |"
    ) in page
    assert "| `TINY_OLD_FLAG` |" not in page


def test_a_renamed_setting_with_a_mistyped_new_name_is_refused_by_name() -> None:
    renamed = [RenamedSetting("TINY_OLD_FLAG", "TINY_FLAGG", date(2026, 12, 7))]
    with pytest.raises(ValueError) as caught:
        render_settings([("worker", _Settings)], renamed)
    assert str(caught.value) == (
        "RENAMED_SETTINGS renames TINY_OLD_FLAG to TINY_FLAGG, which no settings model reads. "
        "Spell the new name as the settings reference does."
    )


def test_a_setting_added_to_a_model_shows_up() -> None:
    """The page follows the models."""

    class _More(_Settings):
        """More.

        Parameters
        ----------
        added
            A new knob.
        """

        added: int = 7

    assert "TINY_ADDED" not in render_settings([("worker", _Settings)])
    assert "`TINY_ADDED`" in render_settings([("worker", _More)])


def test_a_variable_two_components_read_names_both() -> None:
    """The reader column merges the models."""
    page = render_settings([("server", _Settings), ("worker", _Settings)])
    assert page.count("`TINY_FLAG`") == 1
    assert "server, worker" in page


def test_a_variable_without_a_documented_parameter_has_a_visible_gap() -> None:
    """An undocumented field is not silently blank."""

    class _Bare(BaseSettings):
        """Bare."""

        model_config = SettingsConfigDict(env_prefix="TINY_")
        lonely: int = 1

    assert "(not documented)" in render_settings([("worker", _Bare)])


def test_docstring_parameters_reads_numpydoc() -> None:
    """Names, comma lists, wrapped text, blank lines and the next section."""
    parsed = docstring_parameters(_Inner)
    assert parsed["size"] == "How big, in bytes. Over two lines."
    assert parsed["token"] == parsed["other"] == "Shared text. After a blank line."
    assert "nothing" not in parsed
    assert docstring_parameters(BaseModel) == {}


def test_docstring_parameters_of_a_class_without_a_section_is_empty() -> None:
    """No docstring, or no Parameters section, gives nothing."""

    class _NoDoc(BaseModel):
        x: int = 1

    class _NoSection(BaseModel):
        """Only a summary."""

        x: int = 1

    assert docstring_parameters(_NoDoc) == {}
    assert docstring_parameters(_NoSection) == {}


def test_a_later_source_fills_in_a_missing_description() -> None:
    """The first documented text wins; an undocumented field does not hide a documented one."""

    class _Undocumented(BaseSettings):
        """Undocumented."""

        model_config = SettingsConfigDict(env_prefix="TINY_")
        flag: bool = True

    page = render_settings([("worker", _Undocumented), ("server", _Settings)])
    assert "Whether to do it." in page
    assert "worker, server" in page


def test_check_fails_on_a_stale_page_and_names_the_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A page that differs from the code is reported with the regenerating command."""
    pages = {"docs/site/reference/cli.md": "fresh\n"}
    assert main(["--check"], root=tmp_path, generate=lambda: pages) == 1
    out = capsys.readouterr().err
    assert "reference/cli.md" in out
    assert "uv run python scripts/generate_reference.py" in out
    assert main([], root=tmp_path, generate=lambda: pages) == 0
    assert main([], root=tmp_path, generate=lambda: pages) == 0
    page = tmp_path / "docs" / "site" / "reference" / "cli.md"
    assert page.read_text(encoding="utf-8") == "fresh\n"
    assert main(["--check"], root=tmp_path, generate=lambda: pages) == 0
    pages["docs/site/reference/cli.md"] = "newer\n"
    assert main(["--check"], root=tmp_path, generate=lambda: pages) == 1


def test_splice_region_replaces_the_body_at_the_markers_indent() -> None:
    """The body replaces the lines between the markers, indented like the begin marker."""
    text = "a:\n  # generated:begin x\n  - old\n  # generated:end x\nb\n"
    assert splice_region(text, "x", "- one\n- two:\n    - p.md\n", path="m.yml") == (
        "a:\n  # generated:begin x\n  - one\n  - two:\n      - p.md\n  # generated:end x\nb\n"
    )


def test_splice_region_refuses_missing_or_doubled_markers() -> None:
    """A region without exactly one begin and one end marker is an error naming the file."""
    for text in (
        "no markers\n",
        "# generated:begin x\n# generated:begin x\n# generated:end x\n",
        "# generated:end x\n# generated:begin x\n",  # end before begin
        "# generated:begin x # generated:end x\n",  # both on one line
    ):
        with pytest.raises(ValueError, match=r"m\.yml.*generated region x.*begin before end"):
            splice_region(text, "x", "- a\n", path="m.yml")


def test_main_reads_the_files_it_splices_from_its_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a replacement generator, the real one reads from the root it is given."""
    seen: list[Path] = []

    def fake(root: Path) -> dict[str, str]:
        seen.append(root)
        return {"docs/site/reference/cli.md": "from the root\n"}

    monkeypatch.setattr("scripts.reference.site.real_pages", fake)
    assert main([], root=tmp_path) == 0
    assert seen == [tmp_path]
    assert (tmp_path / "docs/site/reference/cli.md").read_text(encoding="utf-8") == (
        "from the root\n"
    )


def test_a_bullet_list_keeps_one_line_per_item() -> None:
    """A list in a docstring stays a list: one item per line, a nested one indented (#654)."""
    text = """Does a thing:
    - first item,
      continued;
    - second:

      * nested a
      * nested b
    - third.

    1. one
    2. two
    Last paragraph,
    on two lines.
    """
    assert paragraphs(text) == (
        "Does a thing:\n\n- first item, continued;\n- second:\n\n    * nested a\n    * nested b"
        "\n- third.\n\n1. one\n2. two Last paragraph, on two lines."
    )


def test_an_indented_list_under_a_paragraph_starts_at_the_margin() -> None:
    """Four spaces after a paragraph and a blank line would be a code block, not a list."""
    assert paragraphs("Summary.\n\nModes:\n  - a\n  - b") == "Summary.\n\nModes:\n\n- a\n- b"
    assert paragraphs("Modes:\n\n  - a\n  - b") == "Modes:\n\n- a\n- b"
    assert paragraphs("Lead:\n- top\n  - nested\n- next") == (
        "Lead:\n\n- top\n    - nested\n- next"
    )


def test_a_wrapped_sentence_that_goes_on_with_a_number_or_a_dash_is_no_list() -> None:
    """A marker opens an item at the start, after an item, or after a line ending in a colon."""
    assert paragraphs("It starts at version\n1. The files go.") == (
        "It starts at version 1. The files go."
    )
    assert paragraphs("A range of 2\n- 3 days.") == "A range of 2 - 3 days."
    assert paragraphs("- an item\n- another") == "- an item\n- another"
    assert paragraphs("- a line of spaces\n  \n- does not end the list") == (
        "- a line of spaces\n- does not end the list"
    )


@pytest.mark.parametrize("on_path", [True, False], ids=["root on the path", "run as a file"])
def test_the_script_runs_the_generator_from_the_reference_package(
    monkeypatch: pytest.MonkeyPatch, on_path: bool
) -> None:
    """``scripts/generate_reference.py`` is the entry point; ``scripts.reference`` does the work.

    Run as a file, Python puts ``scripts/`` on the module path instead of the root, so the
    script adds the root once.
    """
    calls: list[object] = []
    monkeypatch.setattr("scripts.reference.site.main", lambda argv: calls.append(argv) or 3)
    path = [p for p in sys.path if p != generate_reference._ROOT]
    monkeypatch.setattr(sys, "path", [*path, generate_reference._ROOT] if on_path else path)
    assert generate_reference.run(["--check"]) == 3
    assert calls == [["--check"]]
    assert sys.path.count(generate_reference._ROOT) == 1


def test_a_group_page_links_back_to_the_cli_index() -> None:
    """A reader of a group page can reach the options that every command takes."""
    page = render_cli_pages(_fixture_app(), prog="tiny")["reference/cli/tiny-thing.md"]
    note = "Part of the [Command line reference](../cli.md), which lists the options"
    assert note in page
    assert page.index("<!-- Generated by") < page.index(note) < page.index("## `tiny thing make`")


def test_render_api_nav_groups_the_parts() -> None:
    """Each part is a navigation group listing its pages."""
    assert render_api_nav([("Command line", ["reference/cli.md", "reference/cli/env.md"])]) == (
        "- Command line:\n    - reference/cli.md\n    - reference/cli/env.md\n"
    )


def test_check_reports_a_left_over_page_in_an_owned_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A page the code no longer produces, in a generated directory, fails the check."""
    left = tmp_path / "docs/site/reference/rest/gone.md"
    left.parent.mkdir(parents=True)
    left.write_text("old\n", encoding="utf-8")
    assert main(["--check"], root=tmp_path, generate=lambda: {}) == 1
    assert "docs/site/reference/rest/gone.md" in capsys.readouterr().err


def test_writing_deletes_a_left_over_page(tmp_path: Path) -> None:
    """Regenerating removes a page the code no longer produces and keeps the others."""
    keep = {"docs/site/reference/rest/kept.md": "k\n"}
    gone = tmp_path / "docs/site/reference/rest/gone.md"
    gone.parent.mkdir(parents=True)
    gone.write_text("old\n", encoding="utf-8")
    assert main([], root=tmp_path, generate=lambda: keep) == 0
    assert not gone.exists() and (tmp_path / "docs/site/reference/rest/kept.md").is_file()


@pytest.mark.slow
def test_the_committed_pages_are_current() -> None:
    """The real pages equal what the code produces (the CI check, in the test run)."""
    assert main(["--check"]) == 0


def test_the_page_names_are_the_documented_ones() -> None:
    """The constants the docs and CI refer to."""
    assert (CLI_PAGE, SETTINGS_PAGE, STORED_NAMES_PAGE, OPENAPI_PAGE) == (
        "reference/cli.md",
        "reference/settings.md",
        "reference/stored-names.md",
        "reference/openapi.json",
    )


def test_the_stored_names_page_shows_every_name_where_it_is_stored() -> None:
    """One row per listed name, under its place, with the earlier spellings that are read."""
    page = render_stored_names(
        [
            StoredName("lakana.a-b", "table property", "One | two."),
            StoredName("lakana.c", "upload metadata", "Three.", also_read=("lakana.old",)),
        ]
    )
    properties, rest = page.split("## Snapshot summaries")
    assert "| `lakana.a-b` | One \\| two. |" in properties
    assert "| `lakana.c` | Three. Also read, from an earlier release: `lakana.old`. |" in rest


def _fixture_router() -> APIRouter:
    """Build a router with one route.

    Returns
    -------
    APIRouter
        A router with ``GET /api/v1/things``.
    """
    router = APIRouter(prefix="/api/v1/things")

    @router.get("")
    def list_things(limit: int = 10) -> list[str]:
        """List things.

        Parameters
        ----------
        limit
            How many.

        Returns
        -------
        list of str
            The things.
        """
        return []

    return router


def test_the_openapi_document_describes_the_routers_it_is_given() -> None:
    """The document is OpenAPI JSON with the routes of the given routers and a fixed version."""
    text = render_openapi([_fixture_router()])
    doc = json.loads(text)
    assert doc["openapi"].startswith("3.")
    assert list(doc["paths"]) == ["/api/v1/things"]
    assert doc["info"]["title"] == "Lakana platform API"
    assert doc["info"]["version"] == "unreleased"
    assert "https://lakana-labs.github.io/lakana/reference/rest-api/" in doc["info"]["description"]
    assert text.endswith("}\n")
    assert render_openapi([_fixture_router()]) == text


@pytest.mark.slow
def test_the_committed_openapi_document_is_the_platform_api_only() -> None:
    """Every route is under /api/; the Iceberg REST catalog has its own specification."""
    doc = json.loads(real_pages()[SITE_PREFIX + OPENAPI_PAGE])
    assert doc["paths"]
    assert [path for path in doc["paths"] if not path.startswith("/api/")] == []


@pytest.mark.slow
def test_an_instance_serves_the_committed_platform_routes(tmp_path: Path) -> None:
    """``/openapi.json`` of a running instance has the same platform routes as the snapshot."""
    from lakana_core.config import DatabaseConfig
    from lakana_server.app import create_app
    from lakana_server.settings import Settings

    served = create_app(
        Settings(database=DatabaseConfig(url=f"sqlite:///{tmp_path}/x.db"))
    ).openapi()
    committed = json.loads(real_pages()[SITE_PREFIX + OPENAPI_PAGE])
    platform = {path: item for path, item in served["paths"].items() if path.startswith("/api/")}
    assert platform == committed["paths"]


_INTERNAL = re.compile(
    r"lakana_(?:core|server|worker)|\b[a-z_]+\.[a-z_]+\.[a-z_]+|\b[a-z_]+\.[a-z_]+\(|`[A-Za-z]+\.[a-z_]+`"
    r"|__repr|\bmodel_dump\b|\bSecretStr\b|\basyncio\b|`None`"
)


@pytest.mark.slow
def test_no_setting_description_names_internal_code() -> None:
    """The settings page is user documentation: a description names no internal code."""
    page = real_pages()[SITE_PREFIX + SETTINGS_PAGE]
    rows = [line for line in page.splitlines() if line.startswith("| `LAKANA_")]
    assert rows
    bad = [row.split("|")[1].strip() for row in rows if _INTERNAL.search(row.split("|", 5)[5])]
    assert bad == [], f"describe these for a user, not a maintainer: {bad}"


_MAINTAINER_TEXT = re.compile(
    r"lakana_(?:core|server|worker)|\bRaises\b|\bPermissionDenied\b|\bNotFoundError\b"
    r"|\bConflictError\b|\bValidationError\b|install_exception_handlers|\bprincipal\b: "
    r"|`(?:principal|catalog|session|service|settings|request|p)`|\bMapped to\b"
    r"|\bthe authenticated caller\b|\bfor this request\b",
)
"""Words of a maintainer's docstring that have no place in the published contract."""


def _operations() -> list[tuple[str, str, dict]]:
    """List the operations of the committed document.

    Returns
    -------
    list of tuple
        The method, the path and the operation object of each route.
    """
    doc = json.loads(real_pages()[SITE_PREFIX + OPENAPI_PAGE])
    return [
        (method.upper(), path, operation)
        for path, item in doc["paths"].items()
        for method, operation in item.items()
    ]


@pytest.mark.slow
def test_every_route_has_a_summary_and_a_description_for_a_user() -> None:
    """Each operation has a summary and a description that says more than the summary."""
    lacking = []
    for method, path, operation in _operations():
        summary = operation.get("summary", "")
        description = operation.get("description", "")
        if not summary or not description or description.startswith(summary):
            lacking.append(f"{method} {path}")
    assert lacking == []


_MODEL_MAINTAINER_TEXT = re.compile(
    r"lakana_(?:core|server|worker)|\bRaises\b|\bPermissionDenied\b|\bConflictError\b"
    r"|\bValidationError\b|install_exception_handlers|\b[A-Z]\w*Service\b|\.py\b|model_dump"
    r"|(?<![\w.])_[a-z]\w*|`(?:catalog|session|request|p)`|\bMapped to\b"
    r"|\bthe authenticated caller\b|\bfor this request\b|^Parameters$|^-{3,}$|pydantic|\(#\d+\)"
    r"|`(?!PublicKeyCredential)[A-Z]\w*(?<!Out)(?<!In)\.[a-z_]\w*`",
    re.MULTILINE,
)
"""`_MAINTAINER_TEXT` for models: ``principal`` and ``service`` are values of a field there, and
`NotFoundError` the documented ``type`` of an error. A numpydoc section, an issue number and an
attribute of a class of the code (not of a REST model or the browser's `PublicKeyCredential`)
are leaks too."""


@pytest.mark.slow
def test_no_description_in_the_document_shows_maintainer_text() -> None:
    """Internal names and ``Raises`` lines stay in the code, out of the contract.

    The routes' summaries, descriptions and parameters, and since #654 every model's (in the
    components or written in place in a body), their fields' and the answers' texts too, which
    the REST pages show; nearly every field has one (23 of 1,288 had before).
    """
    leaks = []
    for method, path, operation in _operations():
        texts = [(field, operation.get(field, "")) for field in ("summary", "description")]
        texts += [(p["name"], p.get("description", "")) for p in operation.get("parameters", [])]
        for field, text in texts:
            found = _MAINTAINER_TEXT.search(text)
            if found:
                leaks.append(f"{method} {path} {field}: {found.group(0)!r}")
    doc = json.loads(real_pages()[SITE_PREFIX + OPENAPI_PAGE])
    schemas: list[tuple[str, dict]] = []

    def walk(node: object, where: str) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" and isinstance(node.get("properties"), dict):
                schemas.append((where, node))  # not a field that is itself named `properties`
            for key, value in node.items():
                walk(value, f"{where}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{where}/{index}")

    walk(doc, "")
    texts = [
        (f"{where}{f'.{field}' if field else ''}", part.get("description", ""))
        for where, schema in schemas
        for field, part in [("", schema), *schema["properties"].items()]
    ]
    texts += [
        (f"{method.upper()} {path} {status}", answer.get("description", ""))
        for path, item in doc["paths"].items()
        for method, operation in item.items()
        for status, answer in operation.get("responses", {}).items()
    ]
    leaks += [
        f"{where}: {m.group(0)!r}"
        for where, text in texts
        if (m := _MODEL_MAINTAINER_TEXT.search(text))
    ]
    assert leaks == []
    defaults = [
        where for where, text in texts if text in {"Successful Response", "Validation Error"}
    ]
    assert defaults == []
    fastapi = ("/HTTPValidationError", "/ValidationError")  # FastAPI's own models
    undescribed = [
        f"{where}.{field}"
        for where, schema in schemas
        if not where.endswith(fastapi)
        for field, part in schema["properties"].items()
        if not part.get("description")
    ]
    assert undescribed == []


@pytest.mark.slow
def test_every_route_that_needs_a_caller_documents_the_refusal_of_a_missing_one() -> None:
    """Every route answers 401 for a missing or wrong credential, and says so.

    Except the two sign-in link routes, which take no credential: the link is the proof, and a
    link that cannot be used answers 410; and the passkey sign-in options, which only start a
    usernameless sign-in (the sign-in itself answers 401 for a passkey that does not verify).
    """
    no_credential = {
        "POST /api/v1/sign-in/links/describe",
        "POST /api/v1/sign-in/links/redeem",
        "POST /api/v1/sign-in/passkey/options",
        # OIDC sign-in: the flow cookie and the provider's checked answer are the proof (#32)
        "GET /api/v1/sign-in/oidc",
        "POST /api/v1/sign-in/oidc/start",
        "GET /api/v1/sign-in/oidc/callback",
        "POST /api/v1/sign-in/oidc/finish",
        # lakana login: the code and verifier, or the device code, are the proof (#32, PR 3)
        "POST /api/v1/auth/cli/token",
        "POST /api/v1/auth/cli/device",
        "POST /api/v1/auth/cli/device/token",
    }
    missing = [
        f"{method} {path}"
        for method, path, operation in _operations()
        if "401" not in operation["responses"] and f"{method} {path}" not in no_credential
    ]
    assert missing == []


def test_every_route_documents_429_with_retry_after() -> None:
    """Any route may answer 429 for a limit an operator sets, so a later limit is additive (#974).

    The answer is the usual error body, and `Retry-After` says when to ask again. Read from the
    committed document, which `generate_reference.py --check` keeps equal to the code.
    """
    committed = Path(__file__).resolve().parents[2] / "docs" / "site" / OPENAPI_PAGE
    doc = json.loads(committed.read_text(encoding="utf-8"))
    lacking = [
        f"{method} {path}"
        for path, item in doc["paths"].items()
        for method, operation in item.items()
        if operation["responses"].get("429")
        != {
            "description": (
                "Over a limit the server keeps for you, your token or your address, such as one "
                "result page at a time; ask again after the seconds in `Retry-After`. Nothing "
                "was done."
            ),
            "headers": {
                "Retry-After": {
                    "description": "The whole seconds to wait before asking again.",
                    "schema": {"type": "integer", "minimum": 0},
                }
            },
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorOut"}}},
        }
    ]
    assert lacking == []


def test_the_429_of_every_route_is_added_to_a_router_that_does_not_name_it() -> None:
    """The fixture router names no 429; the document has one anyway, with its header."""
    doc = json.loads(render_openapi([_fixture_router()]))
    answer = doc["paths"]["/api/v1/things"]["get"]["responses"]["429"]
    assert answer["headers"]["Retry-After"]["schema"] == {"type": "integer", "minimum": 0}
    assert answer["content"] == {
        "application/json": {"schema": {"$ref": "#/components/schemas/ErrorOut"}}
    }
    assert "ErrorOut" in doc["components"]["schemas"]


@pytest.mark.slow
def test_every_parameter_of_every_route_has_a_description() -> None:
    """Path, query and header parameters say what they are for."""
    lacking = [
        f"{method} {path} {parameter['in']} {parameter['name']}"
        for method, path, operation in _operations()
        for parameter in operation.get("parameters", [])
        if not parameter.get("description")
    ]
    assert lacking == []


def test_the_page_of_the_mcp_tools_describes_every_parameter_and_field() -> None:
    """The texts come from the registry and the SDK's docstrings; a missing one would show."""
    from lakana.mcp._tools import TOOLS
    from scripts.reference.mcp import render_mcp_tools

    page = render_mcp_tools(TOOLS)
    assert [f"## {tool.name}\n" in page for tool in TOOLS] == [True] * len(TOOLS)
    assert "| `limit` | whole number, 1 to 100 | `20` | The most entries of the page. |" in page
    assert "| `columns[].terms` | list of objects |" in page
    assert "| `content` | text or `null` |" in page
    assert "(not documented)" not in page
    assert "None`" not in page
