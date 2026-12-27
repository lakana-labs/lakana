"""Tests for the contract snapshots: SDK, CLI, settings, project files and MCP tools."""

import dataclasses
import enum
import json
import re
from datetime import date
from typing import Annotated, Literal

import pytest
import typer
from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from lakana._deprecation import deprecated, deprecated_alias
from lakana.cli._deprecation import deprecated_command, deprecated_group, renamed_options
from lakana_core.deprecation import DeprecatedKey, RenamedSetting
from scripts.reference.contract import (
    CONTRACT_DIR,
    SURFACES,
    access_file_items,
    cli_items,
    mark_deprecated_keys,
    real_snapshot,
    real_snapshots,
    render_snapshot,
    schema_items,
    sdk_items,
    settings_items,
    snapshot_path,
)
from scripts.reference.sdk import ClientAttribute, SdkApi, SdkResource
from scripts.reference.text import ROOT

SINCE = date(2026, 12, 7)


@pytest.mark.parametrize("surface", SURFACES)
def test_the_snapshots_match_the_code(surface: str) -> None:
    """The committed snapshot is what the code produces (`generate_reference.py --check`)."""
    committed = (ROOT / snapshot_path(surface)).read_text(encoding="utf-8")
    assert committed == real_snapshot(surface), (
        f"{snapshot_path(surface)} is stale: run `uv run python scripts/generate_reference.py`"
    )


def test_the_snapshots_live_in_the_contract_directory() -> None:
    """One file per surface, each naming its surface."""
    assert CONTRACT_DIR == "docs/contract"
    assert set(real_snapshots()) == {f"docs/contract/{s}.json" for s in SURFACES}


def _committed(surface: str) -> dict:
    """Read a committed snapshot's items.

    Parameters
    ----------
    surface
        The surface.

    Returns
    -------
    dict
        Its items.
    """
    doc = json.loads((ROOT / snapshot_path(surface)).read_text(encoding="utf-8"))
    assert doc["surface"] == surface
    return doc["items"]


def test_every_reference_name_is_in_the_sdk_snapshot() -> None:
    """Every heading of the SDK reference names an item: the snapshot is the reference's list."""
    items = _committed("sdk")
    classes: dict[str, str] = {}
    for key, item in items.items():
        if item.get("kind") in {"data class", "enum", "class"}:
            classes[key.removeprefix("data class ").rpartition(".")[2]] = key
    headings = [
        match.group(1)
        for page in (ROOT / "docs/site/reference/sdk").glob("*.md")
        for match in re.finditer(r"^#+ `([^`(]+)", page.read_text(encoding="utf-8"), re.M)
    ]
    assert len(headings) > 500
    missing = []
    for heading in headings:
        first, _, rest = heading.partition(".")
        if first == "client":
            key = f"lakana.Client.{rest}"
        elif first == "lakana":
            key = heading
        else:
            key = classes.get(first, first) + (f".{rest}" if rest else "")
        if key not in items:
            missing.append(heading)
    assert missing == []


def test_a_hidden_alias_is_in_the_cli_snapshot() -> None:
    """An old command and an old option spelling are hidden from help, never from the contract."""
    app = typer.Typer(add_completion=False)
    group = typer.Typer(help="Manage things.")

    def create(
        name: str = typer.Argument(..., help="The name."),
        title: str | None = typer.Option(None, "--title", help="The title."),
    ) -> None:
        """Create a thing."""

    names = renamed_options({"--caption": "--title"}, since=SINCE)
    group.command("create", cls=names)(create)
    deprecated_command(group, "add", create, since=SINCE, instead="thing create")
    app.add_typer(group, name="thing")
    deprecated_group(app, "things", group, since=SINCE, instead="thing")

    items = cli_items(app, (), prog="tiny")
    marker = {"since": "2026-12-07", "removed_in": "1.0.0", "instead": "thing create"}
    assert items["tiny thing add"]["hidden"] is True
    assert items["tiny thing add"]["deprecated"] == marker
    assert "deprecated" not in items["tiny thing create"]
    caption = items["tiny thing create"]["options"][1]
    assert caption == {
        "spellings": ["--caption"],
        "required": False,
        "default": None,
        "hidden": True,
        "deprecated": {"since": "2026-12-07", "removed_in": "1.0.0", "instead": "--title"},
    }
    # A command of an old group is as deprecated as the group, and names its own replacement.
    assert items["tiny things"]["deprecated"] == {**marker, "instead": "thing"}
    assert items["tiny things create"]["deprecated"] == marker
    assert items["tiny things add"]["deprecated"] == marker


class _Mode(enum.Enum):
    fast = "fast"
    slow = "slow"


def test_the_cli_snapshot_describes_arguments_options_and_exit_codes() -> None:
    """Every spelling, the defaults, the allowed values, and each exit code's errors."""
    app = typer.Typer(add_completion=False)

    @app.command()
    def hello(
        name: str = typer.Argument(..., help="Who."),
        more: Annotated[list[str] | None, typer.Argument()] = None,
        loud: bool = typer.Option(False, "--loud/--quiet"),
        mode: Annotated[_Mode, typer.Option("--mode", "-m")] = _Mode.fast,
        tags: Annotated[list[str] | None, typer.Option("--tag")] = None,
        pick: tuple[int, int] = typer.Option((1, 2), "--pick"),
        when: Literal["now", "later"] = typer.Option("now"),
    ) -> None:
        """Greet."""

    @app.command(hidden=True)
    def secret() -> None:
        """Never listed."""

    class Oops(Exception):
        pass

    class Boom(Exception):
        pass

    items = cli_items(app, [(Oops, 3), (Boom, 3), (KeyError, 4)], prog="tiny")
    assert items["tiny"]["kind"] == "group"
    hello_item = items["tiny hello"]
    assert hello_item["kind"] == "command" and "hidden" not in hello_item
    assert hello_item["arguments"] == [
        {"name": "name", "kind": "positional", "required": True, "default": None},
        {
            "name": "more",
            "kind": "positional",
            "required": False,
            "default": None,
            "repeatable": True,
        },
    ]
    options = hello_item["options"]
    assert options[0] == {
        "spellings": ["--loud", "--quiet"],
        "required": False,
        "default": False,
        "flag": True,
    }
    assert options[1] == {
        "spellings": ["--mode", "-m"],
        "required": False,
        "default": "fast",
        "values": ["fast", "slow"],
    }
    assert options[2]["repeatable"] is True
    assert options[3]["default"] == [1, 2]
    assert options[4]["values"] == ["now", "later"]
    assert items["tiny secret"]["hidden"] is True
    assert items["exit code 3"] == {"kind": "exit code", "meaning": ["Boom", "Oops"]}
    assert items["exit code 4"] == {"kind": "exit code", "meaning": ["KeyError"]}


def test_a_default_json_cannot_hold_is_kept_as_its_text() -> None:
    """A path default, say, is written as the text a reader would type."""
    from pathlib import Path

    app = typer.Typer(add_completion=False)

    @app.command()
    def where(at: Annotated[Path, typer.Option("--at")] = Path("a/b")) -> None:
        """Show."""

    assert cli_items(app, (), prog="t")["t"]["options"][0]["default"] == "a/b"


class _Inner(BaseModel):
    size: int = Field(default=5, gt=0, le=10)


class _Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TINY_", env_nested_delimiter="__")
    inner: _Inner = _Inner()
    where: Literal["x", "y"] = "x"
    maybe: Literal["a", "b"] | None = None
    name: str | None = None
    required: str


class _Worker(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TINY_")
    name: str | None = None


def test_settings_carry_their_old_names() -> None:
    """A renamed setting keeps its old environment variable, which the diff then protects."""
    renamed = [RenamedSetting("TINY_OLD_NAME", "TINY_NAME", SINCE)]
    items = settings_items([("server", _Settings), ("worker", _Worker)], renamed)
    assert items["TINY_NAME"] == {
        "type": "text",
        "default": "not set",
        "required": False,
        "readers": ["server", "worker"],
        "old_names": ["TINY_OLD_NAME"],
    }
    assert "old_names" not in items["TINY_WHERE"]


def test_settings_have_their_type_bounds_values_and_default() -> None:
    """What a setting accepts, in parts the diff can compare."""
    items = settings_items([("server", _Settings)])
    assert items["TINY_INNER__SIZE"] == {
        "type": "whole number",
        "default": "5",
        "required": False,
        "readers": ["server"],
        "bounds": {"gt": 0, "le": 10},
    }
    assert items["TINY_WHERE"]["values"] == ["x", "y"]
    assert items["TINY_WHERE"]["type"] == "one of"
    assert items["TINY_MAYBE"]["values"] == ["a", "b"]
    assert "values" not in items["TINY_NAME"]
    assert items["TINY_REQUIRED"]["required"] is True


class _Kind(enum.Enum):
    a = "a"
    b = "b"


@dataclasses.dataclass(frozen=True)
class _Row:
    name: str
    size: int = 3
    tags: list[str] = dataclasses.field(default_factory=list)

    @property
    def label(self) -> str:
        """The label.

        Returns
        -------
        str
            The name.
        """
        return self.name

    def bigger(self, by: int = 1) -> int:
        """Grow it.

        Parameters
        ----------
        by
            How much.

        Returns
        -------
        int
            The new size.
        """
        return self.size + by


class _Err(Exception):
    """An error with its own constructor."""

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)


class _SubErr(_Err):
    """A subclass, with the parent's constructor."""


class _Things:
    """A resource."""

    def get(self, name: str, /, size: int, *args: int, deep: bool = False, **kw: str) -> None:
        """Get one."""

    def fetch(self, name: str) -> None:
        """Fetch one."""

    old_fetch = deprecated_alias("client.things.old_fetch", fetch, since=SINCE)

    @staticmethod
    def make(name: str) -> None:
        """Make one."""


class _Client:
    """The client."""

    def __init__(self, url: str, *, token: str | None = None) -> None:
        self.things = _Things()

    @property
    def version(self) -> str:
        """The version."""
        return "1"


@deprecated(name="tiny.old", since=SINCE, instead="tiny.new")
def _old(x: int) -> int:
    """Do the old thing.

    Parameters
    ----------
    x
        A number.

    Returns
    -------
    int
        `x`.
    """
    return x


def _new(x: int, y: int = 2) -> int:
    """Do the new thing.

    Parameters
    ----------
    x
        A number.
    y
        Another.

    Returns
    -------
    int
        The sum.
    """
    return x + y


class _Public:
    """A data class with an import path."""


class _Built:
    """A class with a constructor of its own, built by the user."""

    def __init__(self, model: object, *, params: dict | None = None) -> None:
        self.model = model
        self.params: dict = params or {}
        self._hidden = 1
        if params:
            self.version: int | None = None
        self.model.x = 1  # an attribute of another object, not of the class
        self.params["a"], self.extra = 1, 2  # only `extra` is an attribute of the class
        (self.first, *self._rest), self.model.y = [1, 2], 3


_Public.__module__ = "tiny.models"
_Built.__module__ = "tiny.models"
_Row.__module__ = "tiny._models"


def test_the_sdk_snapshot_describes_exports_resources_and_data_classes() -> None:
    """Every name with its kind, parameters, defaults and deprecation."""
    api = SdkApi(
        exported=[
            ("Client", _Client),
            ("Err", _Err),
            ("SubErr", _SubErr),
            ("Kind", _Kind),
            ("old", _old),
            ("new", _new),
            ("__version__", "1.2.3"),
        ],
        public={_Client: "Client", _Err: "Err", _SubErr: "SubErr", _Kind: "Kind"},
        errors=[("Err", _Err), ("SubErr", _SubErr)],
        functions={},
        modules={"things": [SdkResource("things", _Things, "")]},
        attributes=[ClientAttribute("token", "str", "")],
        classes=[_Built, _Kind, _Public, _Row],
    )
    items = sdk_items(api, "tiny", _Client)
    assert items["tiny.Client"] == {
        "kind": "class",
        "parameters": [
            {"name": "url", "kind": "positional or keyword", "required": True, "annotation": "str"},
            {
                "name": "token",
                "kind": "keyword only",
                "required": False,
                "default": "None",
                "annotation": "str | None",
            },
        ],
    }
    assert items["tiny.Err"]["base"] == "Exception"
    assert [p["name"] for p in items["tiny.Err"]["parameters"]] == ["message", "code"]
    assert items["tiny.SubErr"] == {"kind": "error", "base": "tiny.Err"}
    assert items["tiny.old"]["deprecated"] == {
        "since": "2026-12-07",
        "removed_in": "1.0.0",
        "instead": "tiny.new",
    }
    assert items["tiny.new"]["parameters"][1] == {
        "name": "y",
        "kind": "positional or keyword",
        "required": False,
        "default": "2",
        "annotation": "int",
    }
    assert items["tiny.new"]["returns"] == "int"
    assert items["tiny.__version__"] == {"kind": "value"}
    assert items["tiny.Client.token"] == {"kind": "attribute"}
    assert items["tiny.Client.version"] == {"kind": "property", "returns": "str"}
    assert items["tiny.Client.things"] == {"kind": "resource"}
    kinds = [
        (p["name"], p["kind"], p["required"]) for p in items["tiny.Client.things.get"]["parameters"]
    ]
    assert kinds == [
        ("name", "positional only", True),
        ("size", "positional or keyword", True),
        ("args", "*args", False),
        ("deep", "keyword only", False),
        ("kw", "**kwargs", False),
    ]
    assert items["tiny.Client.things.old_fetch"]["parameters"] == [
        {"name": "name", "kind": "positional or keyword", "required": True, "annotation": "str"}
    ]
    assert items["tiny.Client.things.old_fetch"]["returns"] == "None"
    assert items["tiny.Client.things.old_fetch"]["deprecated"]["instead"] == "client.things.fetch"
    assert items["tiny.Client.things.make"]["kind"] == "static"
    assert items["tiny.Kind"] == {"kind": "enum", "values": ["a", "b"]}
    assert items["tiny.models._Public"] == {"kind": "data class", "fields": []}
    assert items["tiny.models._Built"] == {
        "kind": "class",
        "parameters": [
            {
                "name": "model",
                "kind": "positional or keyword",
                "required": True,
                "annotation": "object",
            },
            {
                "name": "params",
                "kind": "keyword only",
                "required": False,
                "default": "None",
                "annotation": "dict | None",
            },
        ],
    }
    built = sorted(k for k in items if k.startswith("tiny.models._Built."))
    assert built == [
        "tiny.models._Built.extra",
        "tiny.models._Built.first",
        "tiny.models._Built.model",
        "tiny.models._Built.params",
        "tiny.models._Built.version",
    ]
    assert items["data class _Row"]["fields"] == [
        {"name": "name", "required": True, "annotation": "str"},
        {"name": "size", "required": False, "default": "3", "annotation": "int"},
        {
            "name": "tags",
            "required": False,
            "default": "(made per object)",
            "annotation": "list[str]",
        },
    ]
    assert items["data class _Row.label"] == {"kind": "property", "returns": "str"}
    assert items["data class _Row.bigger"]["parameters"][0]["default"] == "1"


def test_a_snapshot_has_one_item_per_line_sorted() -> None:
    """So that the diff of a pull request reads item by item."""
    text = render_snapshot("x", {"b": {"z": 1, "a": [1]}, "a": {}})
    assert (
        text
        == '{\n  "surface": "x",\n  "items": {\n    "a": {},\n    "b": {"a": [1], "z": 1}\n  }\n}\n'
    )
    assert json.loads(text) == {"surface": "x", "items": {"a": {}, "b": {"a": [1], "z": 1}}}
    assert json.loads(render_snapshot("x", {})) == {"surface": "x", "items": {}}


class _Leaf(BaseModel):
    when: Literal["daily"] | Literal["weekly"] | None = None
    size: int = Field(default=1, ge=1, le=9)
    code: str = Field(default="a", pattern="^[a-z]+$")
    mode: Literal["on"] = "on"


class _Node(BaseModel):
    name: str
    children: list["_Node"] = []
    leaves: dict[str, _Leaf] = {}
    either: _Leaf | int | None = None
    anything: object = None


def test_a_project_file_is_described_from_its_model() -> None:
    """Every key with its types, whether it is required, its default, values and bounds."""
    items = schema_items("tiny.yaml", _Node.model_json_schema())
    assert items["tiny.yaml:name"] == {"type": ["string"], "required": True}
    assert items["tiny.yaml:children"] == {"type": ["array"], "required": False, "default": []}
    assert items["tiny.yaml:children[]"] == {"type": ["object"], "required": False}
    assert "tiny.yaml:children[].children[]" not in items  # a recursive model ends
    assert items["tiny.yaml:leaves.*.when"] == {
        "type": ["null", "string"],
        "required": False,
        "default": None,
        "values": ["daily", "weekly"],
    }
    assert items["tiny.yaml:leaves.*.size"]["bounds"] == {"minimum": 1, "maximum": 9}
    assert items["tiny.yaml:leaves.*.code"]["pattern"] == "^[a-z]+$"
    assert items["tiny.yaml:leaves.*.mode"]["values"] == ["on"]
    assert items["tiny.yaml:either"]["type"] == ["integer", "null", "object"]
    assert "values" not in items["tiny.yaml:either"]
    assert items["tiny.yaml:either.size"]["required"] is False
    assert items["tiny.yaml:anything"]["type"] == ["any"]


def test_two_alternatives_that_reach_one_key_are_merged() -> None:
    """Types join, values join, and a key is required only when both say so."""
    schema = {
        "anyOf": [
            {
                "type": "object",
                "properties": {
                    "a": {"enum": ["x"], "type": "string"},
                    "b": {"enum": ["p"], "type": "string"},
                },
                "required": ["a", "b"],
            },
            {
                "type": "object",
                "properties": {
                    "a": {"enum": ["y", "x"], "type": "string"},
                    "b": {"type": ["integer", "string"]},
                },
                "required": ["a"],
            },
        ]
    }
    items = schema_items("f", schema, at="*")
    assert items["f:*.a"] == {"type": ["string"], "required": True, "values": ["x", "y"]}
    assert items["f:*.b"] == {"type": ["integer", "string"], "required": False}
    assert items["f:*"]["type"] == ["object"]


def test_the_project_files_snapshot_covers_every_kind_of_file() -> None:
    """`lakana.yaml`, the headers, translations, the glossary and the access file."""
    items = _committed("project-files")
    files = {key.partition(":")[0] for key in items}
    assert files == {
        "lakana.yaml",
        "front matter",
        "check header",
        "translation",
        "glossary",
        "access file",
    }
    assert items["front matter:write"]["type"] == ["null", "string"]
    assert "ADMIN" in items["access file:grants[].role"]["values"]
    assert items["lakana.yaml:jobs.*.schedule"]["type"] == ["null", "object"]


def test_a_deprecated_project_file_key_carries_its_marker() -> None:
    """`DEPRECATED_KEYS` shows in the snapshot, so the diff says when a key is deprecated."""
    items = {"lakana.yaml:defaults.layer": {"type": ["string"]}, "glossary:*.synonyms": {}}
    mark_deprecated_keys(
        items,
        [
            DeprecatedKey("lakana.yaml", ("defaults", "layer"), SINCE, "defaults.tier"),
            DeprecatedKey("glossary", ("*", "synonyms"), SINCE, "aliases", removed_in="2.0.0"),
        ],
    )
    assert items["lakana.yaml:defaults.layer"]["deprecated"] == {
        "since": "2026-12-07",
        "removed_in": "1.0.0",
        "instead": "defaults.tier",
    }
    assert items["glossary:*.synonyms"]["deprecated"]["removed_in"] == "2.0.0"


def test_a_deprecated_key_no_model_reads_is_refused_by_name() -> None:
    """A mistyped path would otherwise mark nothing."""
    with pytest.raises(ValueError, match=r"deprecates lakana\.yaml:defaults\.layr, which no model"):
        mark_deprecated_keys({}, [DeprecatedKey("lakana.yaml", ("defaults", "layr"), SINCE, "x")])


def test_the_templates_of_lakana_init_are_in_the_cli_snapshot() -> None:
    """A template removed from `lakana init --template` shows as a removed value."""
    from lakana.cli.project_init import Template

    (template,) = [
        o for o in _committed("cli")["lakana init"]["options"] if "--template" in o["spellings"]
    ]
    assert template["values"] == [t.value for t in Template]
    assert "python" in template["values"]


def test_the_access_file_items_come_from_the_reader_s_public_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A key, a policy kind or a subject prefix the reader gains shows in the snapshot (#1045)."""
    from lakana_core.access import file as access

    monkeypatch.setattr(access, "TOP_KEYS", (*access.TOP_KEYS, "extra"))
    monkeypatch.setattr(access, "GRANT_KEYS", (*access.GRANT_KEYS, "until"))
    monkeypatch.setattr(access, "ROW_FILTER_KEYS", (*access.ROW_FILTER_KEYS, "note"))
    monkeypatch.setattr(access, "COLUMN_MASK_KEYS", (*access.COLUMN_MASK_KEYS, "mode"))
    monkeypatch.setattr(access, "CI_KEYS", (*access.CI_KEYS, "audience"))
    monkeypatch.setattr(access, "CI_KINDS", (*access.CI_KINDS, "preview"))
    monkeypatch.setattr(access, "POLICY_KINDS", (*access.POLICY_KINDS, "row_limit"))
    monkeypatch.setattr(access, "SUBJECT_PREFIXES", (*access.SUBJECT_PREFIXES, "team:"))
    items = access_file_items()
    root = "access file:"
    assert f"{root}extra" in items
    assert f"{root}grants[].until" in items
    assert f"{root}policies[].note" in items and f"{root}policies[].mode" in items
    assert f"{root}ci_trust[].audience" in items
    assert items[f"{root}ci_trust[].kinds[]"]["values"] == ["deploy", "dry_run", "preview"]
    assert items[f"{root}policies[].kind"]["values"] == ["row_filter", "column_mask", "row_limit"]
    for key in (f"{root}grants[].to", f"{root}policies[].to"):
        assert items[key]["values"] == ["user:NAME", "group:NAME", "service:NAME", "team:NAME"]


def test_the_functions_of_the_documented_modules_are_in_the_sdk_snapshot() -> None:
    """`lakana.ml` and `lakana.ingest` are promised, so the check guards them too (#1046)."""
    api = SdkApi(
        exported=[("Client", _Client), ("new", _new)],
        public={_Client: "Client"},
        errors=[],
        functions={},
        modules={},
        attributes=[],
        classes=[],
        module_functions=[("tiny.tools.old", _old)],
        module_classes=[("tiny.tools.Row", _Row)],
        module_aliases=[("tiny.tools.new", "tiny.new")],
    )
    items = sdk_items(api, "tiny", _Client)
    assert items["tiny.tools.old"]["kind"] == "function"
    assert items["tiny.tools.old"]["deprecated"]["instead"] == "tiny.new"
    assert items["tiny.tools.new"] == {"kind": "alias", "of": "tiny.new"}
    assert items["tiny.tools.Row"]["kind"] == "data class"
    assert items["tiny.tools.Row.label"] == {"kind": "property", "returns": "str"}
    committed = _committed("sdk")
    assert committed["lakana.ml.log_metrics"] == {"kind": "alias", "of": "lakana.log_metrics"}
    assert committed["lakana.ml.Model"] == {"kind": "alias", "of": "lakana.Model"}
    for key in (
        "lakana.ingest.connections.get",
        "lakana.ingest.files.read",
        "lakana.ingest.files.list",
        "lakana.ingest.rest.read",
        "lakana.ingest.sql.read",
    ):
        assert committed[key]["kind"] == "function", key
    assert committed["lakana.ingest.rest.PageNumber"]["kind"] == "data class"
    assert committed["lakana.ingest.connections.Endpoint"]["kind"] == "data class"
    assert committed["lakana.ingest.UsageError"] == {
        "kind": "error",
        "base": "lakana.ingest.IngestError",
    }
    assert committed["lakana.ingest.files.SOURCE_MODIFIED"]["value"] == "_source_modified"
    assert committed["lakana.ingest.files.DEFAULT_MAX_BYTES"]["kind"] == "value"
    # `lakana.types` names every data class, also one the package exports itself.
    assert committed["lakana.types.QueryRun"]["kind"] == "class"
    assert committed["lakana.types.SavedQuery"] == {"kind": "alias", "of": "lakana.SavedQuery"}
    assert not [key for key in committed if key.startswith(("data class ", "lakana.resources."))]


class _Listed:
    """A class whose constructor sets its attributes through a list target."""

    def __init__(self) -> None:
        [self.a, self.b, self._c] = 1, 2, 3
        [self.d, [self.e, *self.f]] = 4, [5, 6]


_Listed.__module__ = "tiny.models"


def test_a_list_target_in_a_constructor_names_its_attributes() -> None:
    """``[self.a, self.b] = ...`` sets attributes as a tuple target does (#1044)."""
    api = SdkApi(
        exported=[("Client", _Client)],
        public={_Client: "Client"},
        errors=[],
        functions={},
        modules={},
        attributes=[],
        classes=[_Listed],
    )
    items = sdk_items(api, "tiny", _Client)
    found = sorted(k for k in items if k.startswith("tiny.models._Listed."))
    assert found == [f"tiny.models._Listed.{name}" for name in ("a", "b", "d", "e", "f")]


def _bare(x, y=1):  # ruff: ignore[unannotated-parameter, missing-return-annotation-for-private-function]
    """Take and give anything.

    Parameters
    ----------
    x
        A value.
    y
        Another.

    Returns
    -------
    object
        `x`.
    """
    return x


def test_a_function_without_annotations_records_none() -> None:
    """No ``annotation`` and no ``returns``: nothing to compare, nothing invented (#1044)."""
    api = SdkApi(
        exported=[("Client", _Client), ("bare", _bare)],
        public={_Client: "Client"},
        errors=[],
        functions={},
        modules={},
        attributes=[],
        classes=[],
    )
    assert sdk_items(api, "tiny", _Client)["tiny.bare"] == {
        "kind": "function",
        "parameters": [
            {"name": "x", "kind": "positional or keyword", "required": True},
            {"name": "y", "kind": "positional or keyword", "required": False, "default": "1"},
        ],
    }


def test_the_tools_snapshot_holds_parameters_and_answer_fields_but_no_text() -> None:
    """It comes from the registry the server is built from; descriptions are not promised."""
    from lakana.mcp._tools import TOOLS

    items = _committed("mcp")
    assert set(items) == {tool.name for tool in TOOLS}
    tables = items["list_tables"]
    limit = next(p for p in tables["parameters"] if p["name"] == "limit")
    assert limit == {
        "name": "limit",
        "kind": "keyword only",
        "required": False,
        "default": 100,
        "type": ["integer"],
        "bounds": {"minimum": 1, "maximum": 100},
    }
    assert tables["read_only"] is True
    assert tables["answer"]["items[].owner.name"] == ["string"]
    assert tables["answer"]["next_cursor"] == ["null", "string"]
    assert TOOLS[0].description not in json.dumps(items)
