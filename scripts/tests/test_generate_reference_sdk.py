"""Tests for the Python SDK reference pages, one per resource module of the client."""

from __future__ import annotations

import dataclasses
import enum
import importlib
import importlib.util
import re
import sys
import types
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Generic, Literal, TypeVar

import pytest

from lakana._deprecation import deprecated, deprecated_alias
from lakana.ingest import files
from scripts.reference.contract import sdk_items
from scripts.reference.sdk import (
    DOCUMENTED_MODULES,
    TYPES_MODULE,
    _classes_in,
    annotation_text,
    client_resources,
    data_classes,
    field_type,
    fields_of,
    format_signature,
    import_path,
    render_sdk_pages,
    sdk_api,
)
from scripts.reference.text import DocEntry, NumpyDoc, parse_numpydoc

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "docs" / "site"


class _Sentinel(enum.Enum):
    """A private marker for an argument left out."""

    UNSET = "unset"


class _Opaque:
    """A private default without a name."""


class _Transport:
    """Stands in for the HTTP transport."""


class Colour(enum.Enum):
    """A colour."""

    RED = "red"
    BLUE = "blue"


@dataclasses.dataclass(frozen=True)
class Part:
    """A part of an alpha.

    Parameters
    ----------
    size
        How big it is.
    """

    size: int


@dataclasses.dataclass(frozen=True)
class Alpha:
    """A returned thing.

    Parameters
    ----------
    name
        Its name.
    parts
        What it is made of.
    """

    name: str
    parts: list[Part] = dataclasses.field(default_factory=list)
    kind: Literal["Part", "other"] = "other"

    @property
    def size(self) -> int:
        """The size of all its parts.

        Returns
        -------
        int
            The sum.
        """
        return sum(part.size for part in self.parts)


class FakeError(Exception):
    """Something went wrong.

    Parameters
    ----------
    message
        What happened.
    code
        A machine-readable code.
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class FakeMissing(FakeError):
    """A thing is missing."""


class _Hidden(FakeError):
    """A private base the public error skips over."""


class FakeGone(_Hidden):
    """A thing is gone."""


class Alphas:
    """Read and write alphas.

    The second paragraph
    of the class.

    Parameters
    ----------
    transport
        The transport.
    """

    LIMIT = 3

    def __init__(self, transport: _Transport) -> None:
        self._transport = transport

    def get(
        self,
        name: str,
        *,
        env: str | None = None,
        limit: int = 50,
        since=_Sentinel.UNSET,  # ruff: ignore[unannotated-parameter]
    ) -> Alpha:
        """Get one alpha.

        It is read from the server.

        Parameters
        ----------
        name
            Its name.
        env
            The environment, `a | b`.
        limit
            How many, at most.
        since
            From when.

        Returns
        -------
        Alpha
            The alpha.

        Raises
        ------
        lakana.errors.NotFound
            When absent.
        FakeMissing
            When gone.
        TimeoutError
            When slow.
        """
        raise NotImplementedError

    def _private(self) -> None:
        """Not for a reader."""

    @property
    def count(self) -> int:
        """How many there are.

        Returns
        -------
        int
            The number.
        """
        return 0

    @property
    def label(self):  # ruff: ignore[missing-return-annotation-for-public-function]
        """A label without a type.

        Returns
        -------
        str
            The label.
        """
        return ""

    @staticmethod
    def parse(text: str, /, *rest: str, **extra: object) -> Alpha:
        """Parse an alpha.

        Parameters
        ----------
        text
            The text.
        *rest
            More text.
        **extra
            Options.

        Returns
        -------
        Alpha
            The alpha.
        """
        raise NotImplementedError

    def walk(self, start: int = 0) -> object:
        """Walk the alphas.

        Parameters
        ----------
        start
            Where to start.

        Yields
        ------
        Alpha
            Each alpha.
        """
        yield Alpha("a")


class Deltas:
    """The deltas of a gamma."""

    def __init__(self, transport: _Transport) -> None:
        self._transport = transport

    def first(self) -> int:
        """Read the first delta.

        Returns
        -------
        int
            It.
        """
        return 0


class Gammas:
    """The gammas of a beta."""

    def __init__(self, transport: _Transport) -> None:
        self._transport = transport
        self.deltas = Deltas(transport)
        """A gamma's deltas."""

    def count_all(self) -> int:
        """Count the gammas.

        Returns
        -------
        int
            How many.
        """
        return 0


class Betas:
    """Betas for tasks."""

    def __init__(self, transport: _Transport) -> None:
        self._transport = transport
        self.gammas = Gammas(transport)
        """A beta's gammas."""
        self.label = str(transport)

    def put(self, value: object, keep=_Opaque()) -> None:  # ruff: ignore[unannotated-parameter, function-call-in-parameter-default]
        """Store a value."""

    def many(
        self,
        mark: str | _Sentinel | None = _Sentinel.UNSET,
        rows: dict[str, list[int | None]] | _Rows | None = None,
    ) -> _AlphaList:
        """List alphas.

        Parameters
        ----------
        mark
            A mark.
        rows
            Some rows.

        Returns
        -------
        list of Alpha
            The alphas.
        """
        return []


_AlphaList = list[Alpha]
"""A private alias the page spells out."""
_Rows = list[dict[str, object]]
"""Another one, inside a union."""


def _make(transport: _Transport) -> Alphas:
    """Build an alphas resource the way a factory would.

    Parameters
    ----------
    transport
        The transport.

    Returns
    -------
    Alphas
        The resource.
    """
    return Alphas(transport)


class FakeClient:
    """The fake client.

    It talks to nothing.

    Parameters
    ----------
    url
        Where the server is.
    """

    def __init__(self, url: str | None = None) -> None:
        self._transport = _Transport()
        self.ci_token: Alpha | None = None
        """The alpha it was built from; not a resource."""
        self.region: str = "eu"
        self._seen: int = 0
        self.alphas = Alphas(self._transport)
        self.betas = Betas(self._transport)
        """For the helpers inside a task."""
        self.url_text = url
        self.cache = dict()
        self.made = _make(self._transport)
        self.first = self.second = Alphas(self._transport)
        self._alphas = Alphas(self._transport)
        print("built")

    @classmethod
    def build(cls, url: str) -> FakeClient:
        """Build a client for a URL.

        Parameters
        ----------
        url
            Where the server is.

        Returns
        -------
        FakeClient
            The client.
        """
        return cls(url)

    @property
    def where(self) -> str:
        """The server URL.

        Returns
        -------
        str
            The URL.
        """
        return ""

    def ping(self) -> bool:
        """Ask whether the server answers.

        Returns
        -------
        bool
            Whether it does.

        Raises
        ------
        FakeError
            When it does not.
        """
        raise NotImplementedError


def helper(path: str) -> str:
    """Help with a path.

    Parameters
    ----------
    path
        The path.

    Returns
    -------
    str
        The same path.
    """
    return path


Alphas.__module__ = "fake.resources.alpha"
Betas.__module__ = "fake.resources.beta_gamma"
Gammas.__module__ = "fake.resources.beta_gamma"
Deltas.__module__ = "fake.resources.beta_gamma"
helper.__module__ = "fake.helpers"

FAKE = types.ModuleType("lakana")
FAKE.__all__ = ["Client", "FakeError", "helper", "__version__"]
FAKE.Client = FakeClient
FAKE.FakeError = FakeError
FAKE.helper = helper
FAKE.__version__ = "1.2.3"


def _module(**names: object) -> types.ModuleType:
    """Build a package module that exports the given names.

    Parameters
    ----------
    **names
        Each exported name and its object.

    Returns
    -------
    types.ModuleType
        A module named ``lakana`` with ``__all__`` in the given order.
    """
    module = types.ModuleType("lakana")
    module.__all__ = list(names)
    for name, value in names.items():
        setattr(module, name, value)
    return module


def test_parse_numpydoc_reads_summary_body_and_sections() -> None:
    doc = parse_numpydoc("""Do a thing.

    More words
    here.

    Parameters
    ----------
    a, b
        Shared.
    c : int
        Typed.

    Returns
    -------
    Thing
        The thing.

    Raises
    ------
    lakana.errors.NotFound
        When absent.
    """)
    assert (doc.summary, doc.body) == ("Do a thing.", "More words here.")
    assert [e.name for e in doc.sections["Parameters"]] == ["a", "b", "c"]
    assert doc.sections["Parameters"][2].text == "Typed."
    assert doc.sections["Returns"] == [DocEntry("Thing", "The thing.")]
    assert parse_numpydoc(None) == NumpyDoc("", "", {})


def test_parse_numpydoc_of_a_summary_alone_has_no_body_or_sections() -> None:
    assert parse_numpydoc("Only this.") == NumpyDoc("Only this.", "", {})


def test_client_resources_follow_the_constructor_and_skip_the_rest() -> None:
    found = client_resources(FakeClient, "fake.resources")
    assert [(r.attribute, r.cls.__name__) for r in found] == [
        ("alphas", "Alphas"),
        ("betas", "Betas"),
    ]
    assert found[1].note == "For the helpers inside a task."


def test_format_signature_handles_kinds_defaults_and_sentinels() -> None:
    assert format_signature("client.alphas.get", Alphas.get, bound=True) == (
        "client.alphas.get(name: str, *, env: str | None = None, limit: int = 50, since=UNSET)"
        " -> Alpha"
    )
    assert format_signature(
        "lakana.Client.build", FakeClient.__dict__["build"].__func__, bound=True
    ).startswith("lakana.Client.build(")


def test_format_signature_writes_markers_varargs_and_unnamed_private_defaults() -> None:
    assert format_signature("client.alphas.parse", Alphas.parse, bound=False) == (
        "client.alphas.parse(text: str, /, *rest: str, **extra: object) -> Alpha"
    )
    assert format_signature("client.betas.put", Betas.put, bound=True) == (
        "client.betas.put(value: object, keep=…) -> None"
    )

    def typed(count: int, items: list[int] | None = None):  # ruff: ignore[missing-return-annotation-for-private-function]
        """Take real annotations.

        Parameters
        ----------
        count
            A count.
        items
            Some items.
        """

    typed.__annotations__ = {"count": int, "items": list[int]}
    assert format_signature("f", typed, bound=False) == "f(count: int, items: list[int] = None)"


def test_a_resource_page_shows_methods_with_tables_and_public_errors() -> None:
    pages = render_sdk_pages(FAKE, FakeClient, "fake.resources")
    assert list(pages)[:3] == [
        "reference/sdk/index.md",
        "reference/sdk/client.md",
        "reference/sdk/errors.md",
    ]
    alpha = pages["reference/sdk/alpha.md"]
    assert "\n## `client.alphas`\n" in alpha and "\n### `client.alphas.get`\n" in alpha
    assert "| `name` | `str` | required |" in alpha
    assert "| `lakana.NotFound` | When absent. |" in alpha  # lakana.errors.X → the exported name
    assert "_private" not in alpha and "transport" not in alpha
    assert "reference/sdk/beta-gamma.md" in pages
    assert "(not documented)" in pages["reference/sdk/beta-gamma.md"]  # a missing parameter shows


def test_a_resource_page_shows_every_part_in_order() -> None:
    alpha = render_sdk_pages(FAKE, FakeClient, "fake.resources")["reference/sdk/alpha.md"]
    assert alpha == (
        "# Python SDK: Alpha\n"
        "\n"
        "<!-- Generated by scripts/generate_reference.py from the docstrings of the lakana"
        " package. Do not edit by hand:\n"
        "run `uv run python scripts/generate_reference.py` and commit the result. -->\n"
        "\n"
        "Part of the [Python SDK reference](index.md). The classes its methods return are in"
        " [Data classes](data-classes.md).\n"
        "\n"
        "## `client.alphas`\n"
        "\n"
        "Read and write alphas.\n"
        "\n"
        "The second paragraph of the class.\n"
        "\n"
        "### `client.alphas.get`\n"
        "\n"
        "Signature: `client.alphas.get(name: str, *, env: str | None = None, limit: int = 50,"
        " since=UNSET) -> Alpha`\n"
        "\n"
        "Get one alpha.\n"
        "\n"
        "It is read from the server.\n"
        "\n"
        "| Name | Type | Default | Description |\n"
        "|---|---|---|---|\n"
        "| `name` | `str` | required | Its name. |\n"
        "| `env` | `str | None` | `None` | The environment, `a | b`. |\n"
        "| `limit` | `int` | `50` | How many, at most. |\n"
        "| `since` |  | `UNSET` | From when. |\n"
        "\n"
        "Returns: `Alpha`. The alpha.\n"
        "\n"
        "| Error | When |\n"
        "|---|---|\n"
        "| `lakana.NotFound` | When absent. |\n"
        "| `FakeMissing` | When gone. |\n"
        "| `TimeoutError` | When slow. |\n"
        "\n"
        "### `client.alphas.count`\n"
        "\n"
        "Read-only attribute: `int`\n"
        "\n"
        "How many there are.\n"
        "\n"
        "### `client.alphas.label`\n"
        "\n"
        "Read-only attribute.\n"
        "\n"
        "A label without a type.\n"
        "\n"
        "### `client.alphas.parse`\n"
        "\n"
        "Signature: `client.alphas.parse(text: str, /, *rest: str, **extra: object) -> Alpha`\n"
        "\n"
        "Parse an alpha.\n"
        "\n"
        "| Name | Type | Default | Description |\n"
        "|---|---|---|---|\n"
        "| `text` | `str` | required | The text. |\n"
        "| `*rest` | `str` | any number | More text. |\n"
        "| `**extra` | `object` | any number | Options. |\n"
        "\n"
        "Returns: `Alpha`. The alpha.\n"
        "\n"
        "### `client.alphas.walk`\n"
        "\n"
        "Signature: `client.alphas.walk(start: int = 0) -> object`\n"
        "\n"
        "Walk the alphas.\n"
        "\n"
        "| Name | Type | Default | Description |\n"
        "|---|---|---|---|\n"
        "| `start` | `int` | `0` | Where to start. |\n"
        "\n"
        "Yields: `Alpha`. Each alpha.\n"
    )


def test_a_resource_with_a_note_and_no_parameters_or_members() -> None:
    beta = render_sdk_pages(FAKE, FakeClient, "fake.resources")["reference/sdk/beta-gamma.md"]
    assert beta.startswith("# Python SDK: Beta gamma\n")
    assert "## `client.betas`\n\nFor the helpers inside a task.\n\nBetas for tasks.\n" in beta
    assert (
        "### `client.betas.put`\n\nSignature: `client.betas.put(value: object, keep=…) -> None`"
        in beta
    )
    assert "| `keep` |  | `…` | (not documented) |" in beta
    assert "| Error |" not in beta


def test_a_resource_of_a_resource_has_its_section_on_the_same_page() -> None:
    """`client.models.versions` is documented beside `client.models`, with its own methods."""
    pages = render_sdk_pages(FAKE, FakeClient, "fake.resources")
    beta = pages["reference/sdk/beta-gamma.md"]
    assert "## `client.betas.gammas`\n\nA beta's gammas.\n\nThe gammas of a beta.\n" in beta
    assert "### `client.betas.gammas.count_all`\n" in beta
    assert beta.index("## `client.betas`") < beta.index("## `client.betas.gammas`")
    assert (
        "| `client.betas.gammas` | [Beta gamma](beta-gamma.md) | The gammas of a beta. |"
        in (pages["reference/sdk/index.md"])
    )
    assert "client.betas.label" not in beta
    assert client_resources(Deltas, "fake.resources") == []


def test_a_resource_of_a_resource_of_a_resource_follows_its_parent() -> None:
    """`client.models.ab_tests.runs` is documented after `client.models.ab_tests`."""
    beta = render_sdk_pages(FAKE, FakeClient, "fake.resources")["reference/sdk/beta-gamma.md"]
    assert "## `client.betas.gammas.deltas`\n\nA gamma's deltas.\n" in beta
    assert "### `client.betas.gammas.deltas.first`\n" in beta
    assert beta.index("## `client.betas.gammas`") < beta.index("## `client.betas.gammas.deltas`")


def test_a_signature_spells_out_private_aliases_and_leaves_out_a_sentinel_s_type() -> None:
    """The type of a sentinel default says only "left out"; the page names the sentinel."""
    assert format_signature("client.betas.many", Betas.many, bound=True) == (
        "client.betas.many(mark: str | None = UNSET,"
        " rows: dict[str, list[int | None]] | list[dict[str, object]] | None = None)"
        " -> list[Alpha]"
    )
    beta = render_sdk_pages(FAKE, FakeClient, "fake.resources")["reference/sdk/beta-gamma.md"]
    assert "| `mark` | `str | None` | `UNSET` | A mark. |" in beta


_T = TypeVar("_T")


@dataclasses.dataclass(frozen=True)
class Listed(Generic[_T]):
    """One page.

    Attributes
    ----------
    items
        Its entries.
    """

    items: list[_T]


@dataclasses.dataclass(frozen=True)
class ListedAlphas(Listed[Alpha]):
    """One page of alphas."""


def test_a_generic_class_shows_its_variable_and_a_subclass_the_type_it_chose() -> None:
    """`Page[T]` says `list[T]`; `OrphanPage(Page[Orphan])` says `list[Orphan]`."""
    shown = [
        annotation_text(field_type(cls, field), globals())
        for cls in (Listed, ListedAlphas)
        for field in fields_of(cls)
    ]
    assert shown == ["list[T]", "list[Alpha]"]


class _SchemaLike:
    """A private type a caller may pass: the page cannot name it."""


def _takes(schema: str | _SchemaLike, mark: str | _Sentinel | None = None) -> _SchemaLike:
    """Take a private type.

    Parameters
    ----------
    schema
        A schema.
    mark
        A mark.

    Returns
    -------
    _SchemaLike
        The schema.
    """
    raise NotImplementedError


@pytest.mark.parametrize(
    ("annotations", "private"),
    [
        ({"schema": "str | _SchemaLike", "return": "str"}, "_SchemaLike"),
        ({"schema": "str", "return": "_SchemaLike"}, "_SchemaLike"),
        ({"schema": "str", "mark": "str | _Sentinel | None", "return": "str"}, "_Sentinel"),
    ],
    ids=["an argument", "the answer", "a sentinel's type with another default"],
)
def test_a_private_class_a_caller_passes_or_gets_is_refused(
    monkeypatch: pytest.MonkeyPatch, annotations: dict[str, str], private: str
) -> None:
    """Dropping it hid that `client.tables.create` takes any Arrow C schema object (#654)."""
    monkeypatch.setattr(_takes, "__annotations__", annotations)
    with pytest.raises(ValueError, match=rf"client\.x\.take: {private} is private") as error:
        format_signature("client.x.take", _takes, bound=False)
    assert "give it a public name" in str(error.value)


def test_the_client_page_shows_the_constructor_and_each_member() -> None:
    client = render_sdk_pages(FAKE, FakeClient, "fake.resources")["reference/sdk/client.md"]
    assert client.startswith("# Python SDK: The client\n")
    assert "\nThe fake client.\n\nIt talks to nothing.\n" in client
    assert "\nSignature: `lakana.Client(url: str | None = None)`\n" in client
    assert "| `url` | `str | None` | `None` | Where the server is. |" in client
    assert (
        "\n## `lakana.Client.build`\n\nSignature: `lakana.Client.build(url: str) -> FakeClient`\n"
        in client
    )
    assert "\n## `client.where`\n\nRead-only attribute: `str`\n" in client
    assert "\n## `client.ping`\n" in client
    assert "| `lakana.FakeError` | When it does not. |" in client  # a bare exported name
    assert "transport" not in client
    assert client.index("## `lakana.Client.build`") < client.index("## `client.where`")


def test_the_errors_page_names_the_public_base_and_the_constructor() -> None:
    package = _module(
        Client=FakeClient, FakeError=FakeError, FakeMissing=FakeMissing, FakeGone=FakeGone
    )
    errors = render_sdk_pages(package, FakeClient, "fake.resources")["reference/sdk/errors.md"]
    assert errors.startswith("# Python SDK: Errors\n")
    assert (
        "\n## `lakana.FakeError`\n\nSubclass of `Exception`.\n\nSomething went wrong.\n" in errors
    )
    assert "Signature: `lakana.FakeError(message: str, *, code: str | None = None)`" in errors
    assert "| `code` | `str | None` | `None` | A machine-readable code. |" in errors
    assert (
        "\n## `lakana.FakeMissing`\n\nSubclass of `lakana.FakeError`.\n\nA thing is missing.\n"
        in errors
    )
    assert (
        "\n## `lakana.FakeGone`\n\nSubclass of `lakana.FakeError`.\n" in errors
    )  # _Hidden skipped
    assert errors.count("Signature:") == 1  # only the error that defines its own constructor


def test_every_export_is_on_the_index() -> None:
    index = render_sdk_pages(FAKE, FakeClient, "fake.resources")["reference/sdk/index.md"]
    for name in FAKE.__all__:
        assert f"`lakana.{name}`" in index or f"`{name}`" in index


def test_the_index_carries_the_body_of_the_package_docstring() -> None:
    package = _module(Client=FakeClient)
    package.__doc__ = "Fake SDK.\n\nSome lists are open: keep a <value> you do not know.\n"
    index = render_sdk_pages(package, FakeClient, "fake.resources")["reference/sdk/index.md"]
    assert "Fake SDK." not in index
    intro, _, rest = index.partition("## Exported names")
    assert "Some lists are open: keep a &lt;value&gt; you do not know.\n\n" in intro
    assert rest


def test_the_index_names_each_kind_and_links_each_page() -> None:
    package = _module(
        Client=FakeClient,
        Alpha=Alpha,
        FakeError=FakeError,
        helper=helper,
        LIMIT=3,
        Mode=Literal["fast", "slow"],
        Colour=Colour,
        __version__="1.2.3",
    )
    index = render_sdk_pages(package, FakeClient, "fake.resources")["reference/sdk/index.md"]
    assert index.startswith("# Python SDK reference\n")
    assert "| `lakana.Client` | class | [The client](client.md) |" in index
    assert "| `lakana.Alpha` | class | [Data classes](data-classes.md) |" in index
    assert "| `lakana.Colour` | class | [Data classes](data-classes.md) |" in index
    assert "| `lakana.Mode` | type alias | `Literal['fast', 'slow']` |" in index
    assert "| `lakana.FakeError` | error | [Errors](errors.md) |" in index
    assert "| `lakana.helper` | function | [Helpers](helpers.md) |" in index
    assert "| `lakana.LIMIT` | value |  |" in index
    data = render_sdk_pages(package, FakeClient, "fake.resources")["reference/sdk/data-classes.md"]
    # An exported class no signature names is on the page too, with the name it is imported by.
    assert (
        "## `Colour`\n\nImport: `lakana.Colour`\n\nA colour.\n\nValues: `'red'`, `'blue'`\n" in data
    )
    assert "## `Alpha`\n\nImport: `lakana.Alpha`\n" in data
    # A class of a module with a public name says so; one of a private module says nothing.
    assert "## `Part`\n\nImport: `scripts.tests.test_generate_reference_sdk.Part`\n" in data
    hidden = type("Hidden", (), {"__module__": "scripts._private", "__doc__": "Hidden."})
    assert import_path(hidden, {}, "lakana") is None
    assert "| `lakana.__version__` | version text |  |" in index
    assert "| `client.alphas` | [Alpha](alpha.md) | Read and write alphas. |" in index
    assert "| `client.betas` | [Beta gamma](beta-gamma.md) | Betas for tasks. |" in index


def test_an_exported_function_has_a_page_of_its_module() -> None:
    helpers = render_sdk_pages(FAKE, FakeClient, "fake.resources")["reference/sdk/helpers.md"]
    assert helpers.startswith("# Python SDK: Helpers\n")
    assert "\n## `lakana.helper`\n\nSignature: `lakana.helper(path: str) -> str`\n" in helpers
    assert "Returns: `str`. The same path." in helpers


def test_a_page_produced_twice_is_refused() -> None:
    def clash(value: int) -> int:
        """Clash with a resource page.

        Parameters
        ----------
        value
            A value.

        Returns
        -------
        int
            The value.
        """
        return value

    clash.__module__ = "fake.alpha"
    with pytest.raises(ValueError, match=r"reference/sdk/alpha\.md"):
        render_sdk_pages(_module(Client=FakeClient, clash=clash), FakeClient, "fake.resources")


def test_the_real_sdk_pages_name_only_public_errors() -> None:
    import lakana
    import lakana.ingest
    from lakana.client import Client

    pages = render_sdk_pages(lakana, Client, "lakana.resources", DOCUMENTED_MODULES, TYPES_MODULE)
    text = "\n".join(pages.values())
    assert not re.search(r"lakana\._[A-Za-z]", text) and "(not documented)" not in text
    public = {f"lakana.{n}" for n in lakana.__all__}
    public |= {f"lakana.ingest.{n}" for n in lakana.ingest.__all__}
    public |= {
        f"{m}.{n}"
        for m in (*DOCUMENTED_MODULES, TYPES_MODULE)
        for n in importlib.import_module(m).__all__
    }
    for error in re.findall(r"^\| `([\w.]+)` \|", text, flags=re.MULTILINE):
        if "." in error and not error.startswith("client."):
            assert error in public, error
    for resource in client_resources(Client, "lakana.resources"):
        assert f"## `client.{resource.attribute}`" in text
    assert all(
        "```" not in p and not any(line.startswith("    ") for line in p.splitlines())
        for p in pages.values()
    )


def _url(path: str) -> str:
    """Give the URL a page's path is published at, as the site's directory URLs do.

    Parameters
    ----------
    path
        The page's path under ``docs/site``.

    Returns
    -------
    str
        ``a/b.md`` gives ``a/b/``; ``a/index.md`` gives ``a/``.
    """
    stem = PurePosixPath(path).with_suffix("")
    return f"{stem.parent if stem.name == 'index' else stem}/"


def test_no_sdk_page_takes_the_url_of_another_page_or_shows_maintainer_text() -> None:
    import lakana
    from lakana.client import Client

    pages = render_sdk_pages(lakana, Client, "lakana.resources", DOCUMENTED_MODULES, TYPES_MODULE)
    others = {
        _url(page.relative_to(SITE).as_posix())
        for page in SITE.rglob("*.md")
        if not page.relative_to(SITE).as_posix().startswith("reference/sdk/")
    }
    assert [path for path in pages if _url(path) in others] == []
    assert len({_url(path) for path in pages}) == len(pages)
    text = "\n".join(pages.values())
    leak = re.compile(
        r"lakana_(?:core|server|worker)|install_exception_handlers|NotFoundError|ConflictError"
    )
    assert leak.findall(text) == []
    # No private name, not even bare; only the ingest page may name the column `files.read`
    # adds, `_source_modified`.
    column = files.SOURCE_MODIFIED
    for path, page in pages.items():
        allowed = {column} if path == "reference/sdk/ingest.md" else set()
        assert set(re.findall(r"(?<![\w.])_[A-Za-z]\w*", page)) <= allowed, path


def test_the_data_classes_the_methods_return_have_a_page() -> None:
    """`QueryRun` and the like were named only as return types (#654).

    A class is on the page when a documented signature, attribute or field names it, it is
    public, has no page of its own (the client, a resource, an error) and is no error; an
    exported class is on it even when nothing names it (`test_the_index_names_each_kind_...`).
    """
    pages = render_sdk_pages(FAKE, FakeClient, "fake.resources")
    page = pages["reference/sdk/data-classes.md"]
    assert page.startswith("# Python SDK: Data classes\n")
    assert [line for line in page.splitlines() if line.startswith("## ")] == [
        "## `Alpha`",
        "## `Part`",
    ]
    alpha = page[page.index("## `Alpha`") : page.index("## `Part`")]
    assert alpha == (
        "## `Alpha`\n"
        "\n"
        "Import: `scripts.tests.test_generate_reference_sdk.Alpha`\n"
        "\n"
        "A returned thing.\n"
        "\n"
        "| Field | Type | Description |\n"
        "|---|---|---|\n"
        "| `name` | `str` | Its name. |\n"
        "| `parts` | `list[Part]` | What it is made of. |\n"
        "| `kind` | `Literal['Part', 'other']` | (not documented) |\n"
        "\n"
        "### `Alpha.size`\n"
        "\n"
        "Read-only attribute: `int`\n"
        "\n"
        "The size of all its parts.\n"
        "\n"
    )
    assert "| `size` | `int` | How big it is. |" in page
    index = pages["reference/sdk/index.md"]
    assert "[Data classes](data-classes.md)" in index


def test_the_client_page_documents_the_client_s_attributes() -> None:
    """`from_ci_oidc` says "`ci_token` describes it"; the client page says what that is."""
    client = render_sdk_pages(FAKE, FakeClient, "fake.resources")["reference/sdk/client.md"]
    assert (
        "## `client.ci_token`\n\nAttribute: `Alpha | None`\n\n"
        "The alpha it was built from; not a resource.\n"
    ) in client
    assert client.index("## `client.ci_token`") < client.index("## `client.ping`")
    assert "## `client.region`\n\nAttribute: `str`\n\n## " in client  # without a note
    assert "_seen" not in client
    assert "url_text" not in client and "cache" not in client  # no annotation, no attribute


def test_a_class_named_by_an_evaluated_annotation_is_found_too() -> None:
    """Without ``from __future__ import annotations`` an annotation is the type itself."""
    assert _classes_in(list[Part] | None, {}) == [Part, type(None)]
    assert _classes_in("pa.Schema | Gone", {"pa": types.SimpleNamespace(Schema=Alpha)}) == [Alpha]


def test_two_data_classes_of_one_name_are_refused() -> None:
    """They would share one heading, and a link to it."""
    one = type("Twin", (), {"__module__": "scripts.one"})
    two = type("Twin", (), {"__module__": "scripts.two"})
    with pytest.raises(ValueError, match=r"scripts\.one\.Twin and scripts\.two\.Twin"):
        data_classes([one, two], home="scripts", documented=())


class BareClient:
    """A client with nothing to return.

    Parameters
    ----------
    url
        Where the server is.
    """

    def __init__(self, url: str) -> None:
        self.url = url

    def ping(self) -> bool:
        """Ask the server.

        Returns
        -------
        bool
            Whether it answers.
        """
        return bool(self.url)


def _plain(path: str) -> str:
    """Return a path.

    Parameters
    ----------
    path
        The path.

    Returns
    -------
    str
        The same path.
    """
    return path


_plain.__module__ = "fake.plain"


def test_an_sdk_without_data_classes_has_no_data_classes_page() -> None:
    """Nothing names a class of the SDK, so there is no page and no link to one."""
    pages = render_sdk_pages(_module(Client=BareClient, plain=_plain), BareClient, "none.resources")
    assert "reference/sdk/data-classes.md" not in pages
    assert "Data classes" not in "".join(pages.values())
    assert "Part of the [Python SDK reference](index.md).\n" in pages["reference/sdk/plain.md"]


class Olds:
    """Things with an old spelling."""

    def __init__(self, transport: _Transport) -> None:
        self._transport = transport

    def fetch(self, name: str) -> Alpha:
        """Fetch one alpha.

        Parameters
        ----------
        name
            Its name.

        Returns
        -------
        Alpha
            The alpha.
        """
        return Alpha(name)

    get = deprecated_alias("client.olds.get", fetch, since=date(2026, 12, 7))

    @deprecated(name="client.olds.read", since=date(2026, 12, 7), instead="client.olds.fetch")
    def read(self, name: str) -> Alpha:
        """Read one alpha the old way.

        Parameters
        ----------
        name
            Its name.

        Returns
        -------
        Alpha
            The alpha.
        """
        return Alpha(name)


Olds.__module__ = "old.resources.olds"


class OldClient:
    """A client with deprecated methods."""

    def __init__(self) -> None:
        self.olds = Olds(_Transport())


def test_a_deprecated_name_says_so() -> None:
    """A deprecated method and an alias say since when, until when and what to use."""
    pages = render_sdk_pages(_module(Client=OldClient), OldClient, "old.resources")
    olds = pages["reference/sdk/olds.md"]
    assert (
        "### `client.olds.get`\n\nSignature: `client.olds.get(name: str) -> Alpha`\n\n"
        "**Deprecated** since 2026-12-07, removed in 1.0.0: use `client.olds.fetch`.\n"
    ) in olds
    assert (
        "### `client.olds.read`\n\nSignature: `client.olds.read(name: str) -> Alpha`\n\n"
        "**Deprecated** since 2026-12-07, removed in 1.0.0: use `client.olds.fetch`.\n\n"
        "Read one alpha the old way.\n"
    ) in olds
    assert "**Deprecated**" not in olds.split("### `client.olds.get`")[0]
    assert "class Alpha" not in olds and "data-classes.md" in olds


class ToolError(Exception):
    """A tool failed."""


def fetch(name: str, *, limit: int = 10) -> Alpha:
    """Fetch a thing by name.

    Parameters
    ----------
    name
        Its name.
    limit
        The most parts read.

    Returns
    -------
    Alpha
        The thing.

    Raises
    ------
    ToolError
        When it cannot be fetched.
    """
    if limit < 0:
        raise ToolError(name)
    return Alpha(name, [])


fetch.__module__ = "fake.kit.tools"


def unlisted(name: str) -> str:
    """Help `fetch`; public-looking, but its module does not list it.

    Parameters
    ----------
    name
        A name.

    Returns
    -------
    str
        The same name.
    """
    return name


unlisted.__module__ = "fake.kit.tools"


def _tools(monkeypatch: pytest.MonkeyPatch, *more: str) -> types.ModuleType:
    """Register a documented module ``fake.kit.tools`` in the package ``fake.kit``.

    The module lists `fetch` and the exported `helper` and holds `unlisted` without listing it;
    the package lists `ToolError`, as `lakana.ingest` lists its errors.

    Parameters
    ----------
    monkeypatch
        Registers the modules for the test only.
    *more
        Further names the module lists, each set to a value of its own.

    Returns
    -------
    types.ModuleType
        The module.
    """
    kit = types.ModuleType("fake.kit")
    kit.__all__ = ["ToolError"]
    kit.ToolError = ToolError
    tools = types.ModuleType("fake.kit.tools")
    tools.__all__ = ["fetch", "helper", *more]
    tools.fetch = fetch
    tools.helper = helper
    tools.unlisted = unlisted
    for name in more:
        setattr(tools, name, 42)
    monkeypatch.setitem(sys.modules, "fake.kit", kit)
    monkeypatch.setitem(sys.modules, "fake.kit.tools", tools)
    return tools


def test_the_functions_of_a_documented_module_have_a_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`lakana.ingest.files.read` and the like are part of the reference (#1046)."""
    _tools(monkeypatch)
    pages = render_sdk_pages(FAKE, FakeClient, "fake.resources", modules=["fake.kit.tools"])
    tools = pages["reference/sdk/kit.md"]
    assert tools.startswith("# Python SDK: Kit\n")
    assert (
        "\n## `fake.kit.tools.fetch`\n\nSignature: `fake.kit.tools.fetch(name: str, *,"
        " limit: int = 10) -> Alpha`\n"
    ) in tools
    assert "| `fake.kit.ToolError` | When it cannot be fetched. |" in tools
    assert "## `fake.kit.tools.helper`" not in tools  # the export's own section names it
    helpers = pages["reference/sdk/helpers.md"]
    assert "## `lakana.helper`\n\nAlso `fake.kit.tools.helper`.\n\nSignature:" in helpers
    index = pages["reference/sdk/index.md"]
    assert "## Names of the documented modules" in index
    assert "| `fake.kit.tools.fetch` | function | [Kit](kit.md) |" in index
    assert (
        "| `fake.kit.tools.helper` | function, also `lakana.helper` | [Helpers](helpers.md) |"
        in index
    )
    assert "## `Alpha`" in pages["reference/sdk/data-classes.md"]


def test_a_helper_its_module_does_not_list_stays_out(monkeypatch: pytest.MonkeyPatch) -> None:
    """`__all__` is the promise: `lakana.ml.check_param` stays out like `unlisted` here."""
    _tools(monkeypatch)
    pages = render_sdk_pages(FAKE, FakeClient, "fake.resources", modules=["fake.kit.tools"])
    assert "unlisted" not in "\n".join(pages.values())
    api = sdk_api(FAKE, FakeClient, "fake.resources", ["fake.kit.tools"])
    names = [path for path, _ in [*api.module_functions, *api.module_classes]]
    assert names == ["fake.kit.tools.fetch"]
    assert [path for path, _ in api.module_aliases] == ["fake.kit.tools.helper"]


def test_a_listed_name_the_reference_cannot_document_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A constant without a docstring is promised, but nothing says what it is."""
    _tools(monkeypatch, "LIMIT")
    with pytest.raises(ValueError, match=r"fake\.kit\.tools\.LIMIT is listed in __all__"):
        render_sdk_pages(FAKE, FakeClient, "fake.resources", modules=["fake.kit.tools"])


def test_the_constants_and_errors_of_a_documented_module_are_documented(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The errors of `lakana.ingest` and `files.SOURCE_MODIFIED` are promised (#1068)."""
    source = tmp_path / "constants.py"
    source.write_text(
        '''"""Constants."""
from __future__ import annotations
__all__ = ["COLUMN", "LIMIT", "Broken", "Odd"]
COLUMN = "_seen"
"""The column that is added."""
LIMIT: int = 10
"""The most rows."""
class Broken(Exception):
    """It broke."""
class Odd(Broken):
    """It broke in an odd way."""
    def __init__(self, message: str, *, code: str = "odd") -> None: ...
''',
        encoding="utf-8",
    )
    spec = importlib.util.spec_from_file_location("fake.constants", source)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "fake.constants", module)
    spec.loader.exec_module(module)

    arguments = (FAKE, FakeClient, "fake.resources", ["fake.constants"])
    page = render_sdk_pages(*arguments)["reference/sdk/constants.md"]
    assert "## `fake.constants.COLUMN`\n\nValue: `'_seen'`\n\nThe column that is added.\n" in page
    assert "Subclass of `Exception`.\n\nIt broke.\n" in page
    assert "Subclass of `fake.constants.Broken`.\n\nIt broke in an odd way.\n" in page
    index = render_sdk_pages(*arguments)["reference/sdk/index.md"]
    assert "| `fake.constants.COLUMN` | value | [Constants](constants.md) |" in index
    assert "| `fake.constants.Odd` | error | [Constants](constants.md) |" in index
    items = sdk_items(sdk_api(*arguments), "lakana", FakeClient)
    assert items["fake.constants.COLUMN"] == {"kind": "value", "value": "_seen"}
    assert items["fake.constants.LIMIT"] == {"kind": "value", "value": 10}
    assert items["fake.constants.Broken"] == {"kind": "error", "base": "Exception"}
    assert items["fake.constants.Odd"]["base"] == "fake.constants.Broken"
    assert [p["name"] for p in items["fake.constants.Odd"]["parameters"]] == ["message", "code"]


def test_the_types_module_exports_exactly_the_data_classes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A class a method newly returns joins `lakana.types`, or the generator says so."""
    typed = types.ModuleType("fake.types")
    typed.__all__ = ["Alpha", "Part"]
    typed.Alpha, typed.Part = Alpha, Part
    monkeypatch.setitem(sys.modules, "fake.types", typed)
    arguments = (FAKE, FakeClient, "fake.resources", (), "fake.types")
    data = render_sdk_pages(*arguments)["reference/sdk/data-classes.md"]
    assert "## `Part`\n\nImport: `fake.types.Part`\n" in data
    items = sdk_items(sdk_api(*arguments), "lakana", FakeClient)
    assert items["fake.types.Part"]["kind"] == "data class"

    typed.__all__ = ["Alpha", "helper"]
    typed.helper = helper
    with pytest.raises(ValueError, match=r"Add: Part\. Remove: fake\.types\.helper\."):
        sdk_api(*arguments)


def test_a_documented_module_without_a_list_of_names_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its `__all__` says which names are promised; without one the reference cannot tell."""
    monkeypatch.setitem(sys.modules, "fake.bare", types.ModuleType("fake.bare"))
    with pytest.raises(ValueError, match=r"fake\.bare has no __all__"):
        render_sdk_pages(FAKE, FakeClient, "fake.resources", modules=["fake.bare"])
