"""`ast` discovery of a Python asset: every accepted and refused shape."""

from __future__ import annotations

import ast
import hashlib
import textwrap
import warnings
from typing import Any

import pytest

import lakana_core.projects.python_assets as python_assets_module
from lakana_core.projects.asset_model import (
    MAX_FEATURE_NAMES,
    BatchedDecl,
    ModelSelector,
    OutcomeSetDecl,
    ParsedAsset,
    PredictionsDecl,
    ScoringSetDecl,
    TrainingSetDecl,
)
from lakana_core.projects.discovery import DiscoveredAsset
from lakana_core.projects.frontmatter import parse_front_matter
from lakana_core.projects.issues import ProjectIssue, ProjectValidationError
from lakana_core.projects.parse import ParsedAsset as ReExported
from lakana_core.projects.project_config import AssetDefaults
from lakana_core.projects.python_assets import (
    MODEL_OUTSIDE_LAYERS,
    PYTHON_SOURCE_PREFIX,
    parse_python_asset,
)
from lakana_core.projects.run_policy import RunCaps, run_policy_issues

_PATH = "assets/gold/station_scores.py"

_GOOD = '''\
import polars as pl
from lakana import asset


@asset(
    inputs={"obs": "silver.weather", "stations": "bronze.stations"},
    owner="data-eng",
    tags=["weather"],
    retries=2,
    retry_delay="30s",
    timeout="10m",
    columns={"score": "Anomaly score, 0-1."},
)
def station_scores(obs: pl.DataFrame, stations: pl.DataFrame) -> pl.DataFrame:
    """Anomaly score per station
    from the last week.

    Details that are not part of the description.
    """
    return obs
'''


def _asset(text: str) -> DiscoveredAsset:
    """Build a discovered Python asset.

    Parameters
    ----------
    text
        The file content, dedented.

    Returns
    -------
    DiscoveredAsset
        `gold.station_scores`, kind ``python``.
    """
    return DiscoveredAsset(
        path=_PATH, table="gold.station_scores", text=textwrap.dedent(text), kind="python"
    )


def _parsed(text: str, defaults: AssetDefaults | None = None) -> ParsedAsset:
    """Parse and expect success.

    Parameters
    ----------
    text
        The file content.
    defaults
        `lakana.yaml` defaults.

    Returns
    -------
    ParsedAsset
        The parsed asset.
    """
    result = parse_python_asset(_asset(text), defaults or AssetDefaults())
    assert isinstance(result, ParsedAsset), result
    return result


def _issues(text: str) -> list[ProjectIssue]:
    """Parse and expect issues.

    Parameters
    ----------
    text
        The file content.

    Returns
    -------
    list of ProjectIssue
        The issues.
    """
    result = parse_python_asset(_asset(text), AssetDefaults())
    assert isinstance(result, list), result
    assert result
    assert all(issue.path == _PATH for issue in result)
    return result


def test_parsed_asset_is_one_class() -> None:
    assert ReExported is ParsedAsset


def test_the_spec_example_parses() -> None:
    parsed = _parsed(_GOOD)
    assert parsed.kind == "python"
    assert parsed.table == "gold.station_scores"
    assert parsed.inputs == (("obs", "silver.weather"), ("stations", "bronze.stations"))
    assert parsed.references == ("bronze.stations", "silver.weather")
    assert parsed.sql == ""
    assert (
        parsed.normalized_sql == PYTHON_SOURCE_PREFIX + hashlib.sha256(_GOOD.encode()).hexdigest()
    )
    assert parsed.columns is None
    assert parsed.lineage == {}
    assert parsed.block_line == 5
    assert parsed.body_line == 14
    metadata = parsed.metadata
    assert metadata.description == "Anomaly score per station from the last week."
    assert metadata.owner == "data-eng"
    assert metadata.tags == ("weather",)
    assert metadata.materialize == "table"
    assert (metadata.retries, metadata.retry_delay, metadata.timeout) == (2, 30, 600)
    assert metadata.column_descriptions() == {"score": "Anomaly score, 0-1."}


def test_the_module_attribute_form_and_no_inputs() -> None:
    parsed = _parsed(
        """\
        import lakana

        @lakana.asset()
        def load():
            return None
        """
    )
    assert parsed.inputs == ()
    assert parsed.references == ()
    assert parsed.metadata.description is None


def test_a_comprehension_variable_does_not_rebind_the_decorator() -> None:
    parsed = _parsed(
        """\
        from lakana import asset

        names = [asset for asset in range(3)]

        @asset()
        def load():
            return None
        """
    )
    assert parsed.inputs == ()


def test_a_submodule_import_and_a_later_rebinding_do_not_unbind_the_decorator() -> None:
    parsed = _parsed(
        """\
        import lakana
        import lakana.sub
        from lakana import asset

        @lakana.asset()
        def load():
            return None

        lakana = None
        asset = None
        """
    )
    assert parsed.inputs == ()


def test_an_explicit_description_beats_the_docstring() -> None:
    parsed = _parsed(
        '''\
        from lakana import asset

        @asset(description="Explicit.", owner=None)
        def load():
            """Docstring."""
        '''
    )
    assert parsed.metadata.description == "Explicit."
    assert parsed.metadata.owner is None


def test_yaml_defaults_apply_except_materialize() -> None:
    """A project default of `materialize: view` must not turn a Python asset into a view."""
    parsed = _parsed(
        """\
        from lakana import asset

        @asset()
        def load():
            return None
        """,
        AssetDefaults(owner="platform", materialize="view", retries=4, description="Default."),
    )
    assert parsed.metadata.materialize == "table"
    assert parsed.metadata.owner == "platform"
    assert parsed.metadata.retries == 4
    assert parsed.metadata.description == "Default."


def test_duplicate_input_tables_are_one_reference() -> None:
    parsed = _parsed(
        """\
        from lakana import asset

        @asset(inputs={"a": "bronze.x", "b": "bronze.x"})
        def load(a, *, b):
            return a
        """
    )
    assert parsed.inputs == (("a", "bronze.x"), ("b", "bronze.x"))
    assert parsed.references == ("bronze.x",)


def test_nothing_in_the_file_is_executed() -> None:
    """Module-level code that would raise if run is only parsed."""
    parsed = _parsed(
        """\
        from lakana import asset
        raise SystemExit("deploy must not run this")

        @asset()
        def load():
            return None
        """
    )
    assert parsed.kind == "python"


_HEAD = "from lakana import asset\n"


@pytest.mark.parametrize(
    ("text", "line", "fragment"),
    [
        ("x = 1\n", None, "no function decorated with @asset"),
        (
            "from lakana import asset as a\n@a()\ndef f():\n    pass\n",
            None,
            "aliases and re-exports are not resolved",
        ),
        (
            "import lakana as lk\n@lk.asset()\ndef f():\n    pass\n",
            2,
            "aliases and re-exports are not resolved",
        ),
        ("@asset()\ndef f():\n    pass\n", 1, "aliases and re-exports are not resolved"),
        (
            _HEAD + "asset = print\n@asset()\ndef f():\n    pass\n",
            3,
            "aliases and re-exports are not resolved",
        ),
        (
            _HEAD + "from os import path as asset\n@asset()\ndef f():\n    pass\n",
            3,
            "aliases and re-exports are not resolved",
        ),
        (
            _HEAD + "if True:\n    asset = print\n@asset()\ndef f():\n    pass\n",
            4,
            "aliases and re-exports are not resolved",
        ),
        (
            _HEAD + "match 1:\n    case asset:\n        pass\n@asset()\ndef f():\n    pass\n",
            5,
            "aliases and re-exports are not resolved",
        ),
        (
            _HEAD + "names = [(asset := print) for x in range(2)]\n@asset()\ndef f():\n    pass\n",
            3,
            "aliases and re-exports are not resolved",
        ),
        (
            _HEAD + "names = [x for x in (asset := print, 1)]\n@asset()\ndef f():\n    pass\n",
            3,
            "aliases and re-exports are not resolved",
        ),
        (
            _HEAD + "match {}:\n    case {**asset}:\n        pass\n@asset()\ndef f():\n    pass\n",
            5,
            "aliases and re-exports are not resolved",
        ),
        (
            _HEAD
            + "try:\n    pass\nexcept Exception as asset:\n    pass\n"
            + "@asset()\ndef f():\n    pass\n",
            6,
            "aliases and re-exports are not resolved",
        ),
        (
            "import lakana\nlakana = object()\n@lakana.asset()\ndef f():\n    pass\n",
            3,
            "aliases and re-exports are not resolved",
        ),
        (
            _HEAD + "@asset()\ndef f():\n    pass\n@asset()\ndef g():\n    pass\n",
            6,
            "more than one @asset function",
        ),
        (_HEAD + "@asset()\n@asset()\ndef f():\n    pass\n", 4, "more than one @asset decorator"),
        (
            _HEAD + "import functools\n@functools.cache\n@asset()\ndef f():\n    pass\n",
            3,
            "the asset function must have @asset(...) as its only decorator",
        ),
        (
            _HEAD + "import functools\n@asset()\n@functools.cache\ndef f():\n    pass\n",
            4,
            "the asset function must have @asset(...) as its only decorator",
        ),
        (_HEAD + "@asset()\nasync def f():\n    pass\n", 3, "must not be async"),
        (_HEAD + "@asset(inputs=build())\ndef f():\n    pass\n", 2, "'inputs' must be a literal"),
        (
            _HEAD + "T = 'a.b'\n@asset(inputs={'x': T})\ndef f(x):\n    pass\n",
            3,
            "must be a literal",
        ),
        (_HEAD + "@asset(owner=f'{1}')\ndef f():\n    pass\n", 2, "'owner' must be a literal"),
        (
            _HEAD + "@asset(**options)\ndef f():\n    pass\n",
            2,
            "keyword arguments must be written out",
        ),
        (_HEAD + "@asset(inputs={**base})\ndef f():\n    pass\n", 2, "'inputs' must be a literal"),
        (_HEAD + "@asset({'x': 'a.b'})\ndef f(x):\n    pass\n", 2, "keyword arguments only"),
        (_HEAD + "@asset(deps=['a.b'])\ndef f():\n    pass\n", 2, "unknown argument 'deps'"),
        (
            _HEAD + "@asset(inputs=['a.b'])\ndef f():\n    pass\n",
            2,
            "'inputs' must be a dict of strings",
        ),
        (_HEAD + "@asset(tags='x')\ndef f():\n    pass\n", 2, "'tags' must be a list of strings"),
        (_HEAD + "@asset(owner=3)\ndef f():\n    pass\n", 2, "'owner' must be a string"),
        (
            _HEAD + "@asset(owner={'a': 'b'})\ndef f():\n    pass\n",
            2,
            "'owner' must be a string",
        ),
        (
            _HEAD + "@asset(owner={'a': 1})\ndef f():\n    pass\n",
            2,
            "'owner' must be a literal",
        ),
        (
            _HEAD + "@asset(owner={**base})\ndef f():\n    pass\n",
            2,
            "'owner' must be a literal",
        ),
        (
            _HEAD + "@asset(owner={'a': 'b', 'a': 'c'})\ndef f():\n    pass\n",
            2,
            "argument 'owner' repeats a key",
        ),
        (_HEAD + "@asset(retries='two')\ndef f():\n    pass\n", 2, "retries"),
        (_HEAD + "@asset(retries=-1)\ndef f():\n    pass\n", 2, "retries"),
        (_HEAD + "@asset(timeout='soon')\ndef f():\n    pass\n", 2, "timeout"),
        (_HEAD + "@asset(timeout=1.5)\ndef f():\n    pass\n", 2, "timeout"),
        (_HEAD + "@asset(materialize='view')\ndef f():\n    pass\n", 2, "only materialize 'table'"),
        (
            _HEAD + "@asset(materialize='incremental')\ndef f():\n    pass\n",
            2,
            'a Python asset appends with write="append" and watermark="<column>", '
            "not materialize='incremental'",
        ),
        (_HEAD + "@asset()\ndef f(x):\n    pass\n", 3, "parameter 'x' has no entry in inputs"),
        (
            _HEAD + "@asset(inputs={'y': 'a.b'})\ndef f():\n    pass\n",
            2,
            "inputs names 'y', which is not a parameter",
        ),
        (_HEAD + "@asset(inputs={'x': 'a.b'})\ndef f(x, /):\n    pass\n", 3, "positional-only"),
        (_HEAD + "@asset()\ndef f(*args):\n    pass\n", 3, "*args"),
        (_HEAD + "@asset()\ndef f(**kwargs):\n    pass\n", 3, "**kwargs"),
        (
            _HEAD + "@asset(inputs={'x': 'a.b'})\ndef f(x=None):\n    pass\n",
            3,
            "must not have a default",
        ),
        (
            _HEAD + "@asset(inputs={'x': 'a.b'})\ndef f(*, x=None):\n    pass\n",
            3,
            "must not have a default",
        ),
        (_HEAD + "@asset(inputs={'x': 'weather'})\ndef f(x):\n    pass\n", 2, "input 'x'"),
        (_HEAD + "@asset(inputs={'x': 'a..b'})\ndef f(x):\n    pass\n", 2, "input 'x'"),
    ],
)
def test_refused_shapes(text: str, line: int | None, fragment: str) -> None:
    issues = _issues(text)
    assert any(fragment in issue.message and issue.line == line for issue in issues), issues


def test_a_decorator_above_and_one_below_are_both_issues() -> None:
    issues = _issues(
        _HEAD
        + "import functools\n@functools.cache\n@asset()\n@functools.lru_cache\ndef f():\n    pass\n"
    )
    only = "the asset function must have @asset(...) as its only decorator"
    assert [(i.line, i.message) for i in issues if only in i.message] == [(3, only), (5, only)]


@pytest.mark.parametrize(
    "text", [_HEAD + "@asset(\ndef f():\n", "def f(:\n    pass\n", "x = '\x00'\n"]
)
def test_a_file_that_does_not_parse(text: str) -> None:
    """The line is whatever the interpreter reports; the message is ours."""
    (issue,) = _issues(text)
    assert issue.message.startswith("the file does not parse")


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (RecursionError(), "the file is nested too deeply"),
        (MemoryError(), "the file is nested too deeply"),
        (ValueError("null"), "the file does not parse: it contains a null byte"),
    ],
)
def test_parser_failures_other_than_syntax_errors(
    monkeypatch: pytest.MonkeyPatch, error: Exception, message: str
) -> None:
    """3.11 raises `ValueError` for a null byte, 3.12+ a `SyntaxError`; both branches are pinned."""

    def explode(_text: str) -> None:
        raise error

    monkeypatch.setattr(python_assets_module.ast, "parse", explode)
    (issue,) = _issues("x = 1\n")
    assert issue == ProjectIssue(_PATH, None, message)


def test_a_bare_decorator_is_a_deploy_issue() -> None:
    """`@asset` without parentheses."""
    for text in (
        _HEAD + "@asset\ndef f():\n    pass\n",
        "import lakana\n@lakana.asset\ndef f():\n    pass\n",
    ):
        (issue,) = _issues(text)
        assert issue == ProjectIssue(_PATH, 2, "write @asset(...) with parentheses")


def test_a_nested_function_is_not_an_asset() -> None:
    issues = _issues(_HEAD + "def outer():\n    @asset()\n    def inner():\n        pass\n")
    assert "no function decorated with @asset" in issues[0].message


def test_every_issue_of_a_file_is_reported_together() -> None:
    issues = _issues(
        _HEAD + "@asset(owner=3, inputs={'y': 'a.b'}, nope=1)\ndef f(x, *rest):\n    pass\n"
    )
    assert len(issues) >= 4


def test_deep_nesting_is_an_issue_not_a_crash() -> None:
    issues = _issues("x = " + "(" * 5000 + ")" * 5000 + "\n")
    assert "does not parse" in issues[0].message or "nested too deeply" in issues[0].message


_BIG = "0x" + "f" * 20000


@pytest.mark.parametrize("argument", ["retries", "retry_delay", "timeout"])
def test_an_unprintable_integer_is_a_deploy_issue(argument: str) -> None:
    """An integer past Python's 4300-digit limit must not reach `run_policy_issues`."""
    issues = _issues(_HEAD + f"@asset({argument}={_BIG})\ndef f():\n    pass\n")
    assert any(argument in issue.message and issue.line == 2 for issue in issues), issues


def test_the_front_matter_refuses_an_unprintable_integer() -> None:
    with pytest.raises(ProjectValidationError):
        parse_front_matter(f"/* lakana\nretries: {_BIG}\n*/\nSELECT 1\n", path="a.sql")


def test_the_largest_accepted_values_never_break_run_policy() -> None:
    parsed = _parsed(
        _HEAD
        + "@asset(retries=10000, retry_delay=31536000, timeout=31536000)\ndef f():\n    pass\n"
    )
    assert run_policy_issues([parsed], RunCaps())
    assert isinstance(repr(parsed.metadata), str)


@pytest.mark.parametrize(
    ("text", "line", "fragment"),
    [
        (
            _HEAD + "@asset(owner='a', owner='b')\ndef f():\n    pass\n",
            2,
            "repeats argument 'owner'",
        ),
        (
            _HEAD + "@asset(inputs={'x': 'a.b'})\ndef f(x, x):\n    pass\n",
            3,
            "parameter 'x' is declared twice",
        ),
        (
            _HEAD + "@asset(inputs={'x': 'a.b', 'x': 'c.d'})\ndef f(x):\n    pass\n",
            2,
            "'inputs' repeats a key",
        ),
        (
            _HEAD + "@asset(columns={'c': 'one', 'c': 'two'})\ndef f():\n    pass\n",
            2,
            "'columns' repeats a key",
        ),
    ],
)
def test_duplicates_are_refused(text: str, line: int, fragment: str) -> None:
    issues = _issues(text)
    assert any(fragment in issue.message and issue.line == line for issue in issues), issues


_IDENT = "must not contain a control, format or surrogate character or a line separator"
_FREE = "must not contain a surrogate, a control character other than a newline or tab"
_DEF = "\ndef f():\n    pass\n"


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        (_HEAD + "@asset(owner='\\ud800')" + _DEF, _IDENT),
        (_HEAD + "@asset(owner='a\\x00')" + _DEF, _IDENT),
        (_HEAD + "@asset(owner='a\\u2028b')" + _DEF, _IDENT),
        (_HEAD + "@asset(owner='a\\u200bb')" + _DEF, _IDENT),
        (_HEAD + "@asset(owner='a\\u200db')" + _DEF, _IDENT),
        (_HEAD + "@asset(owner='a\\nb')" + _DEF, _IDENT),
        (_HEAD + "@asset(tags=['a\\x00'])" + _DEF, _IDENT),
        (_HEAD + "@asset(columns={'a\\x00': 'd'})" + _DEF, _IDENT),
        (_HEAD + "@asset(columns={'a\\u200d': 'd'})" + _DEF, _IDENT),
        (_HEAD + "@asset(description='a\\ud800')" + _DEF, _FREE),
        (_HEAD + "@asset(description='a\\x00b')" + _DEF, _FREE),
        (_HEAD + "@asset(description='a\\u202eb')" + _DEF, _FREE),
        (_HEAD + "@asset(description='a\\u2066b')" + _DEF, _FREE),
        (_HEAD + "@asset(description='a\\u200fb')" + _DEF, _FREE),
        (_HEAD + "@asset(description='a\\u061cb')" + _DEF, _FREE),
        (_HEAD + "@asset(description='a\\u2028b')" + _DEF, _FREE),
        (_HEAD + "@asset(description='a\\u2029b')" + _DEF, _FREE),
        (_HEAD + "@asset(description='a\\rb')" + _DEF, _FREE),
        (_HEAD + "@asset(columns={'a': 'd\\x00'})" + _DEF, _FREE),
        (_HEAD + "@asset()\ndef f():\n    '''Doc\\x00string.'''\n", _FREE),
        (_HEAD + "@asset(inputs={'x': 'bronze.\\ud800'})\ndef f(x):\n    pass\n", _IDENT),
        (_HEAD + "@asset(inputs={'x': 'bronze.x\\n'})\ndef f(x):\n    pass\n", _IDENT),
        (_HEAD + "@asset(inputs={'x\\x00': 'bronze.x'})\ndef f(x):\n    pass\n", _IDENT),
        (
            _HEAD + "@asset(inputs={'x': ' bronze.x '})\ndef f(x):\n    pass\n",
            "surrounding whitespace",
        ),
        (
            _HEAD + "@asset(inputs={'x': 'bronze. x'})\ndef f(x):\n    pass\n",
            "surrounding whitespace",
        ),
        (_HEAD + "@asset(inputs={'x': 'bronze.'})\ndef f(x):\n    pass\n", "empty"),
        (_HEAD + "@asset(inputs={'x': '.x'})\ndef f(x):\n    pass\n", "empty"),
    ],
)
def test_unsafe_strings_are_refused(text: str, fragment: str) -> None:
    issues = _issues(text)
    assert any(fragment in issue.message for issue in issues), issues
    assert all(issue.line is not None for issue in issues), issues


_FREE_TEXT = (
    "Wetter \U0001f468\u200d\U0001f469\u200d\U0001f467 "
    "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645 Zoe\u0308 \u00fc\n\tsecond line"
)


def test_free_text_keeps_emoji_zwnj_newlines_and_tabs() -> None:
    """Descriptions are free text: only surrogates, NUL and bidi tricks are refused."""
    literal = repr(_FREE_TEXT)
    parsed = _parsed(_HEAD + f"@asset(description={literal}, columns={{'c': {literal}}})" + _DEF)
    assert parsed.metadata.description == _FREE_TEXT
    assert parsed.metadata.column_descriptions() == {"c": _FREE_TEXT}


def test_a_multi_line_description_is_kept() -> None:
    parsed = _parsed(_HEAD + '@asset(description="""One.\n\nTwo.""")' + _DEF)
    assert parsed.metadata.description == "One.\n\nTwo."


@pytest.mark.parametrize(
    "text", ["a\x00b", "a\ud800b", "a\u202eb", "a\u2028b", "a\u2066b", "a\u200eb", "a\r"]
)
def test_the_front_matter_refuses_unsafe_free_text(text: str) -> None:
    block = f'/* lakana\ndescription: "{text.encode("unicode_escape").decode()}"\n*/\nSELECT 1\n'
    with pytest.raises(ProjectValidationError):
        parse_front_matter(block, path="a.sql")


@pytest.mark.parametrize("field", ["owner", "tags"])
def test_the_front_matter_refuses_an_unsafe_identifier(field: str) -> None:
    value = '"\\uD800"' if field == "owner" else '["a\\u2028b"]'
    with pytest.raises(ProjectValidationError):
        parse_front_matter(f"/* lakana\n{field}: {value}\n*/\nSELECT 1\n", path="a.sql")


def test_the_front_matter_refuses_nul_and_a_surrogate_in_free_text() -> None:
    for value in ('"a\\0b"', '"\\uD800"'):
        with pytest.raises(ProjectValidationError):
            parse_front_matter(f"/* lakana\ndescription: {value}\n*/\nSELECT 1\n", path="a.sql")


def test_the_front_matter_keeps_free_text() -> None:
    block = (
        "/* lakana\n"
        "description: |\n"
        "  Wetter \U0001f468\u200d\U0001f469 \u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645\n"
        "  \tsecond line\n"
        "columns:\n"
        '  c: "one\\ntwo"\n'
        "*/\nSELECT 1\n"
    )
    metadata = parse_front_matter(block, path="a.sql").metadata
    assert "\u200d" in (metadata.description or "")
    assert "\u200c" in (metadata.description or "")
    assert metadata.column_descriptions() == {"c": "one\ntwo"}


_MODEL = '''\
from pathlib import Path

import polars as pl
import lakana
from lakana import asset


@asset(inputs={"train": "gold.training_set"}, output="artifact", keep_versions=2)
def station_scores(train: pl.DataFrame) -> Path:
    """The churn model, retrained on every run."""
    return lakana.output_dir() / "model.json"
'''


def test_an_artifact_asset_parses() -> None:
    parsed = _parsed(_MODEL)
    assert (parsed.output, parsed.keep_versions, parsed.kind) == ("artifact", 2, "python")
    assert parsed.inputs == (("train", "gold.training_set"),)
    assert parsed.metadata.description == "The churn model, retrained on every run."
    assert (_parsed(_GOOD).output, _parsed(_GOOD).keep_versions) == ("table", None)
    assert _parsed(_MODEL.replace(", keep_versions=2", "")).keep_versions is None
    assert _parsed(_MODEL.replace("keep_versions=2", "keep_versions=2147483647")).keep_versions == (
        2**31 - 1
    )


_TRAINED = _MODEL.replace('output="artifact"', 'output="model"').replace(
    'return lakana.output_dir() / "model.json"', "return lakana.Model(train)"
)


def test_a_model_asset_is_read() -> None:
    parsed = _parsed(_TRAINED)
    assert (parsed.output, parsed.keep_versions, parsed.kind) == ("model", 2, "python")
    assert parsed.inputs == (("train", "gold.training_set"),)
    assert _parsed(_TRAINED.replace(", keep_versions=2", "")).keep_versions is None


def test_a_model_outside_the_layers_is_refused() -> None:
    """Its params and metrics are tables in its namespace, which only a layer can hold."""
    found = parse_python_asset(
        DiscoveredAsset(
            path=_PATH, table="models.churn", text=textwrap.dedent(_TRAINED), kind="python"
        ),
        AssetDefaults(),
    )
    assert isinstance(found, list)
    assert [issue.message for issue in found] == [
        MODEL_OUTSIDE_LAYERS.format(
            params="models.churn__params", metrics="models.churn__metrics", name="churn"
        )
    ]
    # An artifact may stay where it is.
    artifact = DiscoveredAsset(
        path=_PATH, table="models.churn", text=textwrap.dedent(_MODEL), kind="python"
    )
    assert isinstance(parse_python_asset(artifact, AssetDefaults()), ParsedAsset)


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            "keep_versions=2",
            'materialize="table"',
            "argument 'materialize' does not apply to an artifact asset; remove it",
        ),
        (
            "keep_versions=2",
            'columns={"a": "b"}',
            "argument 'columns' does not apply to an artifact asset; remove it",
        ),
        (
            "keep_versions=2",
            'write="append", watermark="ts"',
            "argument 'write' does not apply to an artifact asset; remove it",
        ),
        (
            "keep_versions=2",
            'kind="feature"',
            "argument 'kind' does not apply to an artifact asset; remove it",
        ),
        (
            "keep_versions=2",
            "keep_versions=0",
            "argument 'keep_versions' must be an integer of at least 1",
        ),
        (
            '"gold.training_set"',
            '"gold.station_scores"',
            "an artifact asset cannot read its own artifact (gold.station_scores); "
            "remove it from inputs",
        ),
    ],
)
def test_a_model_asset_follows_the_artifact_rules(old: str, new: str, message: str) -> None:
    assert old in _TRAINED
    assert message in [issue.message for issue in _issues(_TRAINED.replace(old, new))]


def test_a_model_asset_cannot_yield() -> None:
    source = _TRAINED.replace("return lakana.Model(train)", "yield lakana.Model(train)")
    assert [issue.message for issue in _issues(source)] == [
        "a model asset returns one lakana.Model; it cannot yield. Return the model, or write a "
        "table"
    ]


def test_decimals_is_read_from_the_decorator_and_defaults_to_float() -> None:
    assert _parsed(_GOOD).decimals == "float"
    assert _parsed(_MODEL).decimals == "float"
    assert _parsed(_GOOD.replace("@asset(", '@asset(decimals="exact", ', 1)).decimals == "exact"
    assert _parsed(_GOOD.replace("@asset(", '@asset(decimals="float", ', 1)).decimals == "float"
    both = _MODEL.replace("keep_versions=2", 'keep_versions=2, decimals="exact"')
    assert _parsed(both).decimals == "exact"


_DECIMALS = "argument 'decimals' must be 'float' or 'exact'"


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        ('decimals="fixed"', _DECIMALS + ", got 'fixed'"),
        ("decimals=3", "argument 'decimals' must be a string"),
        ("decimals=None", "argument 'decimals' must be a string"),
        ("decimals=KIND", "argument 'decimals' must be a literal"),
        ('decimals=f"{KIND}"', "argument 'decimals' must be a literal"),
        ("decimals=" + "9" * 4000, "argument 'decimals' must be a string"),
    ],
)
def test_a_wrong_decimals_is_a_deploy_issue(argument: str, message: str) -> None:
    source = _GOOD.replace("@asset(", f"@asset({argument}, ", 1)
    messages = [issue.message for issue in _issues(source)]
    assert messages == [message]
    assert not any("9999" in text for text in messages)


_KEEP = "argument 'keep_versions' must be an integer of at least 1"
_TOO_MANY = "argument 'keep_versions' must be at most 2147483647; remove it to keep every version"


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (
            'output="artifact"',
            'output="models"',
            "argument 'output' must be 'table', 'artifact' or 'model', got 'models'",
        ),
        ('output="artifact"', "output=KIND", "argument 'output' must be a literal"),
        ('output="artifact"', 'output=f"{KIND}"', "argument 'output' must be a literal"),
        ('output="artifact"', "output=3", "argument 'output' must be a string"),
        ('output="artifact"', "output=None", "argument 'output' must be a string"),
        ("keep_versions=2", "keep_versions=0", _KEEP),
        ("keep_versions=2", "keep_versions=-1", _KEEP),
        ("keep_versions=2", "keep_versions=True", _KEEP),
        ("keep_versions=2", "keep_versions=2.0", _KEEP),
        ("keep_versions=2", 'keep_versions="2"', _KEEP),
        ("keep_versions=2", "keep_versions=2147483648", _TOO_MANY),
        ("keep_versions=2", "keep_versions=" + "9" * 4000, _TOO_MANY),
        ("keep_versions=2", "keep_versions=-" + "9" * 4000, _KEEP),
        (
            'output="artifact", ',
            "",
            "argument 'keep_versions' applies only to an asset with output=\"artifact\" or "
            'output="model"; remove it or set one of them',
        ),
        (
            "keep_versions=2",
            'materialize="table"',
            "argument 'materialize' does not apply to an artifact asset; remove it",
        ),
        (
            "keep_versions=2",
            'columns={"a": "b"}',
            "argument 'columns' does not apply to an artifact asset; remove it",
        ),
        (
            '"gold.training_set"',
            '"gold.station_scores"',
            "an artifact asset cannot read its own artifact (gold.station_scores); "
            "remove it from inputs",
        ),
        ("keep_versions=2", 'incremental_key="id"', "unknown argument 'incremental_key'"),
    ],
)
def test_an_artifact_argument_that_is_wrong_is_a_deploy_issue(
    old: str, new: str, message: str
) -> None:
    """Each issue names the field and what to do."""
    assert old in _MODEL
    assert message in [issue.message for issue in _issues(_MODEL.replace(old, new))]


@pytest.mark.parametrize("digits", [4300, 5000])
def test_a_huge_integer_is_an_issue_not_an_exception(digits: int) -> None:
    """Python refuses to turn a number of over 4300 digits into text: nothing may try."""
    for argument in ("keep_versions", "output"):
        source = _MODEL.replace("keep_versions=2", f"{argument}={'9' * digits}")
        if argument == "output":
            source = source.replace('output="artifact", ', "")
        messages = [issue.message for issue in _issues(source)]
        assert messages
        assert not any("9999" in message for message in messages)


def test_a_table_asset_may_still_read_its_own_table() -> None:
    source = _GOOD.replace('"silver.weather"', '"gold.station_scores"')
    assert _parsed(source).output == "table"


@pytest.mark.parametrize("output", ['"models"', "3", "None"])
def test_a_badly_shaped_output_does_not_also_blame_keep_versions(output: str) -> None:
    """`keep_versions` is fine with `output="artifact"`; only `output` is reported."""
    source = _MODEL.replace('output="artifact"', f"output={output}")
    messages = [issue.message for issue in _issues(source)]
    assert len(messages) == 1
    assert messages[0].startswith("argument 'output' must be ")


def test_a_badly_shaped_output_still_reports_a_bad_keep_versions() -> None:
    """The two are independent problems; each is reported."""
    source = _MODEL.replace('output="artifact"', 'output="models"').replace(
        "keep_versions=2", "keep_versions=0"
    )
    assert [issue.message for issue in _issues(source)] == [
        "argument 'output' must be 'table', 'artifact' or 'model', got 'models'",
        _KEEP,
    ]


@pytest.mark.parametrize(
    ("argument", "dropped"),
    [
        ('output="models"', set()),
        ("output=KIND", {"output"}),
        ("output=3", {"output"}),
        ("output=None", {"output"}),
        ("unknown=1", set()),
        ("keep_versions=KIND", {"keep_versions"}),
        ("tags=3, owner='x'", {"tags"}),
    ],
)
def test_arguments_report_which_keys_they_dropped(argument: str, dropped: set[str]) -> None:
    """No logic depends on the wording of an issue: the dropped keys are returned."""
    import ast

    call = ast.parse(f"asset({argument})", mode="eval").body
    assert isinstance(call, ast.Call)
    issues: list[ProjectIssue] = []
    _, left_out = python_assets_module._arguments(call, "a.py", issues)
    assert left_out == dropped


def test_a_non_literal_output_does_not_also_blame_keep_versions() -> None:
    """`output=KIND` is dropped and reported once; `keep_versions=2` is not blamed for it."""
    source = _MODEL.replace('output="artifact"', "output=KIND")
    assert [issue.message for issue in _issues(source)] == ["argument 'output' must be a literal"]


def test_a_syntax_warning_does_not_leave_the_parser(recwarn: pytest.WarningsRecorder) -> None:
    r"""`ast.parse` warns about `'\d'`; the deploy neither prints it nor fails on it."""
    parsed = _parsed(_HEAD + "PATTERN = '\\d+'\n@asset()\ndef f():\n    pass\n")

    assert parsed.kind == "python"
    assert not [w for w in recwarn if issubclass(w.category, SyntaxWarning)]


def test_a_syntax_warning_is_not_raised_as_an_error() -> None:
    """With warnings turned into errors, the file still parses."""
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        parsed = _parsed(_HEAD + "PATTERN = '\\d+'\n@asset()\ndef f():\n    pass\n")

    assert parsed.kind == "python"


def test_two_threads_never_parse_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """The filter swap around a parse is process-wide, so parses take turns."""
    import threading
    import time

    real_parse = python_assets_module.ast.parse
    lock = threading.Lock()
    inside = 0
    most = 0

    def slow_parse(*args: Any, **kwargs: Any) -> ast.Module:  # ruff: ignore[any-type]
        nonlocal inside, most
        with lock:
            inside += 1
            most = max(most, inside)
        time.sleep(0.01)
        try:
            return real_parse(*args, **kwargs)
        finally:
            with lock:
                inside -= 1

    monkeypatch.setattr(python_assets_module.ast, "parse", slow_parse)
    source = _HEAD + "@asset()\ndef f():\n    pass\n"
    kinds: list[str] = []

    def parse_some() -> None:
        kinds.extend(_parsed(source).kind for _ in range(5))

    threads = [threading.Thread(target=parse_some) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert kinds == ["python"] * 20
    assert most == 1


def test_a_value_error_other_than_a_null_byte_is_not_called_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a null byte is reported as one; any other `ValueError` gets its own text."""

    def explode(_text: str) -> None:
        raise ValueError("something else")

    monkeypatch.setattr(python_assets_module.ast, "parse", explode)
    (issue,) = _issues("x = 1\n")
    assert issue == ProjectIssue(
        _PATH, None, "the file does not parse: Python could not read it as source text"
    )


@pytest.mark.parametrize(
    ("decorator", "echoed"),
    [
        ("@asset(output='" + "o" * 5000 + "')", "'output'"),
        ("@asset(materialize='" + "m" * 5000 + "')", "materialize"),
        ("@asset(" + "k" * 5000 + "=1)", "unknown argument"),
    ],
)
def test_a_message_that_echoes_a_value_bounds_it(decorator: str, echoed: str) -> None:
    """A long value in the file never makes a long message."""
    issues = _issues(_HEAD + decorator + "\ndef f():\n    pass\n")
    assert any(echoed in issue.message for issue in issues)
    assert all(len(issue.message) < 400 for issue in issues)


def test_a_long_parameter_name_is_bounded_in_its_messages() -> None:
    """The parameter name in "declared twice" and "no entry" is cut."""
    name = "p" * 5000
    issues = _issues(_HEAD + f"@asset()\ndef f({name}, {name}):\n    pass\n")
    assert any("declared twice" in issue.message for issue in issues)
    assert any("has no entry in inputs" in issue.message for issue in issues)
    assert all(len(issue.message) < 400 for issue in issues)


def test_an_escape_in_a_value_is_written_out() -> None:
    """A terminal escape in an echoed value reaches the message as text."""
    issues = _issues(_HEAD + "@asset(output='\\x1b[31mred')\ndef f():\n    pass\n")
    assert all("\x1b" not in issue.message for issue in issues)
    assert any("\\x1b[31mred" in issue.message for issue in issues)


@pytest.mark.parametrize(
    "text",
    [
        _HEAD + "class K:\n    @asset()\n    def f(self):\n        pass\n",
        _HEAD + "if True:\n    @asset()\n    def f():\n        pass\n",
        _HEAD + "try:\n    @asset()\n    def f():\n        pass\nexcept ImportError:\n    pass\n",
    ],
    ids=["class method", "conditional", "try block"],
)
def test_a_definition_that_is_not_at_the_top_level_is_not_an_asset(text: str) -> None:
    """Only a function in the module body is found."""
    (issue,) = _issues(text)
    assert "no function decorated with @asset" in issue.message


@pytest.mark.parametrize(
    "argument",
    ["owner=b'x'", "tags={'a'}", "inputs={'x': b'a.b'}", "tags=[b'x']", "description=b''"],
)
def test_bytes_and_sets_are_not_literals_an_asset_accepts(argument: str) -> None:
    """A bytes or a set literal is refused as a non-literal."""
    issues = _issues(_HEAD + f"@asset({argument})\ndef f(x):\n    pass\n")
    assert any("must be a literal" in issue.message for issue in issues), issues


def test_a_file_with_a_byte_order_mark_that_reaches_the_parser_is_an_issue() -> None:
    """Discovery drops a BOM; one that survives (inside the text) is a syntax error, not a crash."""
    (issue,) = _issues("x = 1\n\ufeffy = 2\n")
    assert issue.message.startswith("the file does not parse")


def test_connections_are_read_from_the_decorator_and_default_to_none() -> None:
    assert _parsed(_GOOD).connections == ()
    declared = _GOOD.replace("@asset(", '@asset(connections=["crm-db", "files"], ', 1)
    assert _parsed(declared).connections == ("crm-db", "files")
    assert _parsed(_GOOD.replace("@asset(", "@asset(connections=[], ", 1)).connections == ()
    assert _parsed(_GOOD.replace("@asset(", "@asset(connections=None, ", 1)).connections == ()


def test_the_most_connections_an_asset_may_declare_is_accepted() -> None:
    names = ", ".join(f'"c{index}"' for index in range(16))
    parsed = _parsed(_GOOD.replace("@asset(", f"@asset(connections=[{names}], ", 1))
    assert parsed.connections == tuple(f"c{index}" for index in range(16))


_SEVENTEEN = ", ".join(f'"c{index}"' for index in range(17))


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        ('connections="crm-db"', "argument 'connections' must be a list of strings"),
        ("connections={'a': 'b'}", "argument 'connections' must be a list of strings"),
        ("connections=[1]", "argument 'connections' must be a literal"),
        ("connections=NAMES", "argument 'connections' must be a literal"),
        ('connections=["crm-db", "crm-db"]', "connection `crm-db` is listed twice"),
        (f"connections=[{_SEVENTEEN}]", "an asset declares at most 16 connections"),
        (
            'connections=["CRM"]',
            "connection names are lower-case letters, digits and '-', starting with a letter, "
            "at most 63; got 'CRM'",
        ),
        (
            'connections=["1db"]',
            "connection names are lower-case letters, digits and '-', starting with a letter, "
            "at most 63; got '1db'",
        ),
        (
            'connections=["' + "a" * 64 + '"]',
            "connection names are lower-case letters, digits and '-', starting with a letter, "
            "at most 63; got '" + "a" * 64 + "'",
        ),
        (
            'connections=["crm-db\\n"]',
            "connection names are lower-case letters, digits and '-', starting with a letter, "
            "at most 63; got 'crm-db\\n'",
        ),
    ],
)
def test_a_wrong_connections_is_a_deploy_issue_at_the_decorator(
    argument: str, message: str
) -> None:
    source = _GOOD.replace("@asset(", f"@asset({argument}, ", 1)
    issues = _issues(source)
    assert [issue.message for issue in issues] == [message]
    assert issues[0].line == 5  # the decorator's line in `_GOOD`


def test_a_bad_and_a_repeated_connection_are_both_reported() -> None:
    source = _GOOD.replace("@asset(", '@asset(connections=["Bad", "ok", "ok"], ', 1)
    assert [issue.message for issue in _issues(source)] == [
        "connection names are lower-case letters, digits and '-', starting with a letter, "
        "at most 63; got 'Bad'",
        "connection `ok` is listed twice",
    ]


_APPEND_NEEDS_WATERMARK = (
    "`write: append` needs `watermark:` — the column whose largest value the next run starts after"
)


def test_the_write_model_is_read_from_the_decorator() -> None:
    source = _GOOD.replace(
        "@asset(", '@asset(write="merge", key=["id", "region"], watermark="updated_at", ', 1
    )
    metadata = _parsed(source).metadata
    assert (metadata.write, metadata.key, metadata.watermark) == (
        "merge",
        ("id", "region"),
        "updated_at",
    )
    plain = _parsed(_GOOD).metadata
    assert (plain.write, plain.key, plain.watermark) == (None, (), None)
    appended = _parsed(_GOOD.replace("@asset(", '@asset(write="append", watermark="ts", ', 1))
    assert (appended.metadata.write, appended.metadata.watermark) == ("append", "ts")


@pytest.mark.parametrize(
    "arguments", ['write="replace", key=["id"]', 'write="append", watermark="ts", key=["id"]']
)
def test_a_key_is_accepted_with_every_write_mode(arguments: str) -> None:
    """A key identifies a row whatever the write mode."""
    assert _parsed(_GOOD.replace("@asset(", f"@asset({arguments}, ", 1)).metadata.key == ("id",)


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        ('write="upsert"', "write must be one of replace, append, merge, history; got 'upsert'"),
        ('write="append"', _APPEND_NEEDS_WATERMARK),
        ('write="merge"', "`write: merge` needs `key:` — the columns that identify a row"),
        ('write="merge", key=[]', "`write: merge` needs `key:` — the columns that identify a row"),
        (
            'watermark="ts"',
            "`write: replace` takes no `watermark:`; to add only new rows use `write: append`",
        ),
        ('write="merge", key=["id", "id"]', "key column `id` is listed twice"),
        (
            'write="merge", key=["i\\u200bd"]',
            "a key column must not contain a control, format or surrogate character or a line "
            "separator",
        ),
        (
            'write="append", watermark="t\\u2028s"',
            "watermark must not contain a control, format or surrogate character or a line "
            "separator",
        ),
        ("write=3", "argument 'write' must be a string"),
        ("key=3", "argument 'key' must be a list of strings or one string"),
        ("watermark=['ts']", "argument 'watermark' must be a string"),
    ],
)
def test_a_wrong_write_model_is_a_deploy_issue_at_the_decorator(
    argument: str, message: str
) -> None:
    source = _GOOD.replace("@asset(", f"@asset({argument}, ", 1)
    issues = _issues(source)
    assert [issue.message for issue in issues] == [message]
    assert issues[0].line == 5  # the decorator's line in `_GOOD`


@pytest.mark.parametrize("argument", ['write="append", watermark="ts"', 'key=["id"]'])
def test_an_artifact_asset_takes_no_write_model(argument: str) -> None:
    name = argument.split("=", 1)[0]
    messages = [issue.message for issue in _issues(_MODEL.replace("keep_versions=2", argument))]
    assert f"argument {name!r} does not apply to an artifact asset; remove it" in messages


_EVOLVE_NEEDS_REPLACE = (
    'evolve_schema=True works with write="replace" (the default) only; remove evolve_schema, '
    "or replace the table instead of appending, merging or keeping its history"
)


def test_evolve_schema_is_read_from_the_decorator_of_a_replacing_asset() -> None:
    """A Python asset opts in to schema evolution; the manifest gets it from the metadata."""
    evolving = _parsed(_GOOD.replace("@asset(", "@asset(evolve_schema=True, ", 1))
    assert evolving.metadata.evolve_schema is True
    assert evolving.metadata.write is None
    explicit = _parsed(_GOOD.replace("@asset(", '@asset(write="replace", evolve_schema=True, ', 1))
    assert explicit.metadata.evolve_schema is True
    off = _parsed(_GOOD.replace("@asset(", "@asset(evolve_schema=False, ", 1))
    assert off.metadata.evolve_schema is False
    assert _parsed(_GOOD).metadata.evolve_schema is None
    unset = _parsed(_GOOD.replace("@asset(", "@asset(evolve_schema=None, ", 1))
    assert unset.metadata.evolve_schema is None


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        ('write="append", watermark="ts", evolve_schema=True', _EVOLVE_NEEDS_REPLACE),
        ('write="merge", key=["id"], evolve_schema=True', _EVOLVE_NEEDS_REPLACE),
        ('evolve_schema="yes"', "argument 'evolve_schema' must be True or False"),
        ("evolve_schema=1", "argument 'evolve_schema' must be True or False"),
    ],
)
def test_a_wrong_evolve_schema_is_a_deploy_issue_at_the_decorator(
    argument: str, message: str
) -> None:
    source = _GOOD.replace("@asset(", f"@asset({argument}, ", 1)
    issues = _issues(source)
    assert [issue.message for issue in issues] == [message]
    assert issues[0].line == 5


@pytest.mark.parametrize(
    "argument", ['write="append", watermark="ts"', 'write="merge", key=["id"]']
)
def test_evolve_schema_false_is_the_default_and_fits_every_write(argument: str) -> None:
    parsed = _parsed(_GOOD.replace("@asset(", f"@asset({argument}, evolve_schema=False, ", 1))
    assert parsed.metadata.evolve_schema is False


def test_an_artifact_asset_takes_no_evolve_schema() -> None:
    messages = [
        issue.message for issue in _issues(_MODEL.replace("keep_versions=2", "evolve_schema=True"))
    ]
    assert messages == ["argument 'evolve_schema' does not apply to an artifact asset; remove it"]
    kept = _parsed(_MODEL.replace("keep_versions=2", "evolve_schema=False"))
    assert kept.metadata.evolve_schema is None


def test_ctx_is_the_context_and_not_an_input() -> None:
    source = _GOOD.replace(
        "def station_scores(obs: pl.DataFrame, stations: pl.DataFrame)",
        "def station_scores(ctx, obs: pl.DataFrame, stations: pl.DataFrame)",
    )
    parsed = _parsed(source)
    assert parsed.inputs == (("obs", "silver.weather"), ("stations", "bronze.stations"))
    alone = _parsed(_HEAD + "@asset()\ndef customers(ctx):\n    pass\n")
    assert alone.inputs == ()
    assert alone.references == ()


def test_an_input_named_ctx_is_refused_with_one_issue() -> None:
    issues = _issues(_HEAD + "@asset(inputs={'ctx': 'silver.a'})\ndef f(ctx):\n    pass\n")
    assert [(issue.line, issue.message) for issue in issues] == [
        (2, "`ctx` is the asset's context; give the input another parameter name")
    ]


def test_the_decorator_takes_the_model_fields() -> None:
    """kind, grain, key (as a string), references and checks reach the metadata."""
    parsed = parse_python_asset(
        _asset(
            "from lakana import asset\n\n"
            '@asset(kind="dimension", grain="One row per store.", key="store_id",\n'
            '       references={"region_id": "gold.dim_region"}, checks={"key": "warn"})\n'
            "def dim_store():\n    return None\n"
        ),
        AssetDefaults(),
    )
    assert isinstance(parsed, ParsedAsset)
    meta = parsed.metadata
    assert (meta.kind, meta.grain, meta.key) == ("dimension", "One row per store.", ("store_id",))
    assert meta.references == {"region_id": "gold.dim_region"}
    assert meta.checks == {"key": "warn"}


def test_a_dimension_without_a_key_is_refused_in_a_decorator() -> None:
    """The kind rules apply to a Python asset, on the decorator's line."""
    issues = parse_python_asset(
        _asset(
            "from lakana import asset\n\n"
            '@asset(kind="dimension", grain="One row per store.")\n'
            "def dim_store():\n    return None\n"
        ),
        AssetDefaults(),
    )
    assert isinstance(issues, list)
    assert "is a dimension and needs `key:`" in issues[0].message


def test_model_fields_are_refused_on_an_artifact_asset() -> None:
    """An artifact is not a table: it has no kind, key or references."""
    issues = parse_python_asset(
        _asset(
            "from lakana import asset\n\n"
            '@asset(output="artifact", kind="fact")\n'
            "def model(ctx):\n    return 'x'\n"
        ),
        AssetDefaults(),
    )
    assert isinstance(issues, list)
    assert any("argument 'kind' does not apply to an artifact asset" in i.message for i in issues)


def test_the_decorator_takes_measures() -> None:
    """A two-level literal reaches the metadata, `not_over` as a list."""
    meta = _parsed(
        "from lakana import asset\n\n"
        '@asset(kind="fact", grain="One row per day.", key="day",\n'
        '       measures={"amount": {"aggregation": "sum", "currency": "EUR"},\n'
        '                 "stock": {"aggregation": "sum", "additivity": "semi",\n'
        '                           "not_over": ["day"], "unit": "count"}})\n'
        "def fact_days():\n    return None\n"
    ).metadata
    assert meta.measures["amount"].currency == "EUR"
    assert meta.measures["stock"].not_over == ("day",)


@pytest.mark.parametrize(
    ("argument", "expected"),
    [
        ('{"m": {"aggregation": AGG, "unit": "count"}}', "argument 'measures' must be a literal"),
        ('{"m": {"x": {"y": "z"}}}', "argument 'measures' must be a literal"),
        (
            '{"m": {"aggregation": "sum", "aggregation": "avg"}}',
            "argument 'measures' repeats a key",
        ),
        ('["amount"]', "argument 'measures' must be a dict of dicts"),
    ],
)
def test_a_measures_argument_that_is_not_a_literal_is_refused(argument: str, expected: str) -> None:
    issues = _issues(
        "from lakana import asset\n\nAGG = 'sum'\n\n"
        f'@asset(kind="fact", grain="g", key="none", measures={argument})\n'
        "def f():\n    return None\n"
    )
    assert expected in [issue.message for issue in issues]


def test_measures_on_an_artifact_asset_and_on_a_dimension_are_refused() -> None:
    artifact = _issues(
        "from lakana import asset\n\n"
        '@asset(output="artifact", measures={"m": {"aggregation": "sum", "unit": "count"}})\n'
        "def f():\n    return None\n"
    )
    assert "argument 'measures' does not apply to an artifact asset; remove it" in [
        issue.message for issue in artifact
    ]
    dimension = _issues(
        "from lakana import asset\n\n"
        '@asset(kind="dimension", grain="g", key="id",\n'
        '       measures={"m": {"aggregation": "sum", "unit": "count"}})\n'
        "def dim_x():\n    return None\n"
    )
    assert any("measures belong on a fact or wide table" in i.message for i in dimension)


@pytest.mark.parametrize(
    "argument",
    [
        '{"m": {**OTHER}}',
        '{"m": {1: "sum"}}',
        "{**OTHER}",
        '{1: {"aggregation": "sum"}}',
        '{"m": {"aggregation": "sum"}, "m": {"aggregation": "avg"}}',
        '{"m": "sum"}',
    ],
)
def test_odd_measures_displays_are_refused_without_running_code(argument: str) -> None:
    issues = _issues(
        "from lakana import asset\n\nOTHER = {}\n\n"
        f'@asset(kind="fact", grain="g", key="none", measures={argument})\n'
        "def f():\n    return None\n"
    )
    assert issues


def test_the_decorator_takes_a_label_and_long_form_columns() -> None:
    metadata = _parsed(
        "from lakana import asset\n\n"
        '@asset(label="Scores", columns={"score": {"label": "Score", "description": "0-1."},\n'
        '                                "id": "The id."})\n'
        "def scores():\n    return None\n"
    ).metadata
    assert metadata.label == "Scores"
    assert metadata.column_labels() == {"score": "Score"}
    assert metadata.column_descriptions() == {"score": "0-1.", "id": "The id."}


def test_a_label_on_an_artifact_asset_is_refused() -> None:
    issues = _issues(
        "from lakana import asset\n\n"
        '@asset(output="artifact", label="Model")\n'
        "def f():\n    return None\n"
    )
    assert "argument 'label' does not apply to an artifact asset; remove it" in [
        issue.message for issue in issues
    ]


_DIMENSION = (
    'write="history", kind="dimension", grain="One row per station and version.", '
    'key=["station_id"], '
)


def test_a_python_asset_keeps_history_with_its_options() -> None:
    source = _GOOD.replace(
        "@asset(", f'@asset({_DIMENSION}valid_from="observed_at", close_missing=True, ', 1
    )
    metadata = _parsed(source).metadata
    assert (metadata.write, metadata.valid_from, metadata.close_missing) == (
        "history",
        "observed_at",
        True,
    )


@pytest.mark.parametrize(
    ("argument", "message"),
    [
        (
            'write="history", key=["station_id"]',
            "`write: history` keeps the versions of a dimension's or a feature table's rows; "
            "declare `kind: dimension` or `kind: feature`, with `grain:` and `key:`",
        ),
        (
            f'{_DIMENSION}watermark="ts"',
            "`write: history` takes no `watermark:`; its SELECT returns the current state of "
            "every row, and each run compares it with the open versions",
        ),
        ("close_missing=True", "`close_missing:` works with `write: history` only"),
        ("close_missing=1", "argument 'close_missing' must be True or False"),
        ("valid_from=3", "argument 'valid_from' must be a string"),
    ],
)
def test_a_wrong_history_model_is_a_deploy_issue_at_the_decorator(
    argument: str, message: str
) -> None:
    source = _GOOD.replace("@asset(", f"@asset({argument}, ", 1)
    assert message in [issue.message for issue in _issues(source)]


def test_an_artifact_asset_takes_no_history_options() -> None:
    source = _MODEL.replace("keep_versions=2", "close_missing=True")
    messages = [issue.message for issue in _issues(source)]
    assert "argument 'close_missing' does not apply to an artifact asset; remove it" in messages


def test_a_python_reference_may_name_the_rows_time() -> None:
    source = _GOOD.replace(
        "@asset(",
        '@asset(references={"station_id": {"to": "gold.dim_station", "at": "observed_at"}}, ',
        1,
    )
    metadata = _parsed(source).metadata
    assert metadata.reference_times() == {"station_id": "observed_at"}


def test_the_decorator_takes_health() -> None:
    """`health=` reaches the metadata as the flat map."""
    parsed = parse_python_asset(
        _asset(
            "from lakana import asset\n\n"
            '@asset(health={"volume": "block", "range": {"price": "off"}})\n'
            "def f():\n    return None\n"
        ),
        AssetDefaults(),
    )
    assert isinstance(parsed, ParsedAsset)
    assert parsed.metadata.health == {"range.price": "off", "volume": "block"}


def test_health_is_refused_on_an_artifact_asset() -> None:
    """Like the other table-only arguments."""
    issues = parse_python_asset(
        _asset(
            "from lakana import asset\n\n"
            '@asset(output="artifact", health="off")\n'
            "def f():\n    return None\n"
        ),
        AssetDefaults(),
    )
    assert isinstance(issues, list)
    assert any("argument 'health' does not apply to an artifact asset" in i.message for i in issues)


def test_a_python_feature_asset_reads_time() -> None:
    parsed = _parsed(
        _HEAD + '@asset(inputs={}, kind="feature", grain="g", key="id", time="day")' + _DEF
    )
    assert (parsed.metadata.kind, parsed.metadata.key, parsed.metadata.time) == (
        "feature",
        ("id",),
        "day",
    )


def test_time_must_be_a_string() -> None:
    issues = _issues(_HEAD + "@asset(inputs={}, time=3)" + _DEF)
    assert [issue.message for issue in issues] == ["argument 'time' must be a string"]


def test_an_artifact_asset_takes_no_time() -> None:
    issues = _issues(_HEAD + '@asset(output="artifact", time="day")' + _DEF)
    assert [issue.message for issue in issues] == [
        "argument 'time' does not apply to an artifact asset; remove it",
        "`time:` is for a feature table or a fact; declare `kind: feature` or `kind: fact`, or "
        "remove `time:`",
    ]


def test_a_python_feature_asset_follows_the_feature_rules() -> None:
    issues = _issues(
        _HEAD + '@asset(kind="feature", grain="g", key=["id", "day"], time="day")' + _DEF
    )
    assert [issue.message for issue in issues] == [
        "`time:` column `day` is also in `key:`; for a feature table `key:` names the entity "
        "alone (such as `customer_id`) and `time:` the moment. Remove `day` from `key:`."
    ]


_TS_FORM = (
    "Training set `train`: write it as `lakana.training_set(spine=..., features=[...])` with "
    "`import lakana`, or as `training_set(...)` with `from lakana import training_set`; aliases, "
    "variables and positional arguments are not resolved"
)
_TS_PREFIX = "Training set `train`: "
_TS_SPINE = 'spine= must name a table or view, such as "gold.churn_spine"'
_TS_FEATURES = (
    'features= must be a list of feature tables or "table.column" names, such as '
    '["gold.customer_features"]'
)


def _with_training_set(call: str, imports: str = "import lakana\n") -> str:
    """Write an artifact asset whose input `train` is the given training-set expression.

    Parameters
    ----------
    call
        The expression of input `train`, as the file writes it.
    imports
        The lines above the decorator; the decorator is the line after them.

    Returns
    -------
    str
        The file's content.
    """
    return (
        f"{imports}@lakana.asset(inputs={{'train': {call}}}, output='artifact')\n"
        "def m(train):\n    pass\n"
    )


def test_a_training_set_input_is_read() -> None:
    parsed = _parsed("""
import lakana
@lakana.asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.s", features=["gold.f", "gold.g.x"], time="as_of"
        ),
        "other": "gold.o",
    },
    output="artifact",
)
def m(train, other): ...
""")
    assert parsed.training_sets == (
        ("train", TrainingSetDecl("gold.s", ("gold.f", "gold.g.x"), "as_of")),
    )
    assert parsed.inputs == (("other", "gold.o"),)
    assert parsed.references == ("gold.o", "gold.s")


def test_the_imported_name_works_too() -> None:
    parsed = _parsed("""
from lakana import asset, training_set
@asset(
    inputs={"train": training_set(spine="gold.s", features=("gold.f",), time=None)},
    output="artifact",
)
def m(train): ...
""")
    assert parsed.training_sets == (("train", TrainingSetDecl("gold.s", ("gold.f",), None)),)
    assert parsed.inputs == ()
    assert parsed.references == ("gold.s",)


def test_training_sets_keep_the_parameter_order_and_share_references() -> None:
    parsed = _parsed("""
import lakana
@lakana.asset(
    inputs={
        "b": lakana.training_set(spine="gold.s", features=["gold.f"]),
        "a": "gold.s",
        "c": lakana.training_set(spine="gold.t", features=["gold.f"]),
    },
    output="artifact",
)
def m(c, a, b): ...
""")
    assert [name for name, _ in parsed.training_sets] == ["c", "b"]
    assert parsed.inputs == (("a", "gold.s"),)
    assert parsed.references == ("gold.s", "gold.t")


@pytest.mark.parametrize(
    ("imports", "call"),
    [
        (
            "import lakana\nfrom lakana import training_set as ts\n",
            'ts(spine="gold.s", features=["gold.f"])',
        ),
        ("import lakana\n", 'lakana.training_set("gold.s", ["gold.f"])'),
        ("import lakana\n", 'lakana.training_set(spine="gold.s", features=FEATURES)'),
        ("import lakana\n", 'lakana.training_set(spine="gold.s", features=[f for f in X])'),
        (
            "import lakana\nimport other\n",
            'other.training_set(spine="gold.s", features=["gold.f"])',
        ),
        ("import lakana\n", 'training_set(spine="gold.s", features=["gold.f"])'),
        (
            "import lakana\nfrom lakana import training_set\ntraining_set = len\n",
            'training_set(spine="gold.s", features=["gold.f"])',
        ),
        ("import lakana\n", 'lakana.training_set(spine="gold.s")'),
        ("import lakana\n", 'lakana.training_set(spine="gold.s", features=["gold.f"], x=1)'),
        ("import lakana\n", "lakana.training_set(**KW)"),
    ],
)
def test_a_training_set_the_deploy_cannot_read_is_refused_in_words(imports: str, call: str) -> None:
    issues = _issues(_with_training_set(call, imports))
    assert [(i.line, i.message) for i in issues] == [(imports.count("\n") + 1, _TS_FORM)]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ('spine="churn_spine", features=["gold.f"]', _TS_SPINE),
        ('spine="gold.", features=["gold.f"]', _TS_SPINE),
        ('spine="gold. ", features=["gold.f"]', _TS_SPINE),
        ('spine="gold/x.s", features=["gold.f"]', _TS_SPINE),
        ('spine="gold.s\\u200b", features=["gold.f"]', _TS_SPINE),
        ('spine=3, features=["gold.f"]', _TS_SPINE),
        ('spine="gold.s", features="gold.f"', _TS_FEATURES),
        ('spine="gold.s", features=[]', _TS_FEATURES),
        ('spine="gold.s", features=None', _TS_FEATURES),
        ('spine="gold.s", features={"gold.f"}', _TS_FEATURES),
        ('spine="gold.s", features=["f"]', _TS_FEATURES),
        ('spine="gold.s", features=["gold.f", 3]', _TS_FEATURES),
        ('spine="gold.s", features=["gold..f"]', _TS_FEATURES),
        ('spine="gold.s", features=["gold.f\\x00"]', _TS_FEATURES),
        (
            'spine="gold.s", features=["gold.f", "gold.f"]',
            "features= lists `gold.f` twice; list it once",
        ),
        (
            'spine="gold.s", features=[' + ", ".join(f'"gold.f{i}"' for i in range(101)) + "]",
            (
                "features= lists 101 names; at most 100 can be joined in one training set: name "
                "whole feature tables instead of their columns, or combine features in fewer "
                "feature assets"
            ),
        ),
        (
            'spine="gold.s", features=["gold.f"], time=3',
            'time= must be a string: name the spine\'s time column, as in time="as_of"',
        ),
        (
            'spine="gold.s", features=["gold.f"], time=""',
            "time= must not be empty; name the spine's column that holds each row's time, or "
            "leave time= out to use the time the spine's asset declares",
        ),
        ('spine="gold.s", features=["gold.f"], time="as\\u200bof"', f"time= {_IDENT}"),
    ],
)
def test_a_training_set_refuses_what_the_sdk_refuses(arguments: str, message: str) -> None:
    issues = _issues(_with_training_set(f"lakana.training_set({arguments})"))
    assert [(i.line, i.message) for i in issues] == [(2, _TS_PREFIX + message)]


def test_a_training_set_may_list_the_most_names() -> None:
    names = ", ".join(f'"gold.f{i}"' for i in range(MAX_FEATURE_NAMES))
    parsed = _parsed(_with_training_set(f'lakana.training_set(spine="gold.s", features=[{names}])'))
    [(_, declared)] = parsed.training_sets
    assert len(declared.features) == MAX_FEATURE_NAMES == 100


def test_a_training_set_follows_the_ctx_and_parameter_rules() -> None:
    call = 'lakana.training_set(spine="gold.s", features=["gold.f"])'
    issues = _issues(
        f"import lakana\n@lakana.asset(inputs={{'ctx': {call}, 'train': {call}}}, "
        "output='artifact')\ndef m(ctx):\n    pass\n"
    )
    assert [(i.line, i.message) for i in issues] == [
        (2, "`ctx` is the asset's context; give the input another parameter name"),
        (2, "inputs names 'train', which is not a parameter"),
    ]


def test_a_training_set_beside_a_bad_input_reports_both() -> None:
    issues = _issues(
        "import lakana\n@lakana.asset(inputs={'train': lakana.training_set(spine='s', "
        "features=['gold.f']), 'other': 'weather'}, output='artifact')\n"
        "def m(train, other):\n    pass\n"
    )
    assert [i.message for i in issues] == [
        _TS_PREFIX + _TS_SPINE,
        "input 'other': Expected a dotted 'namespace.table' name, got 'weather'.",
    ]


@pytest.mark.parametrize(
    "call", ['str("gold.t")', 'lakana.table("gold.t")', 'dict(spine="gold.s", features=["gold.f"])']
)
def test_another_call_as_an_input_is_not_a_literal(call: str) -> None:
    issues = _issues(_with_training_set(call))
    assert [(i.line, i.message) for i in issues] == [
        (2, "argument 'inputs' must be a literal"),
        (3, "parameter 'train' has no entry in inputs"),
    ]


def test_an_alias_given_up_reads_as_another_call() -> None:
    imports = "import lakana\nfrom lakana import training_set as ts\nts = str\n"
    issues = _issues(_with_training_set('ts("gold.t")', imports))
    assert [i.message for i in issues] == [
        "argument 'inputs' must be a literal",
        "parameter 'train' has no entry in inputs",
    ]


def _with_batched(call: str, imports: str = "import lakana\n", tail: str = "") -> str:
    """Write a table asset whose input `rows` is the given expression.

    Parameters
    ----------
    call
        The expression of input `rows`, as the file writes it.
    imports
        The lines above the decorator; the decorator is the line after them.
    tail
        More decorator arguments, each followed by a comma.

    Returns
    -------
    str
        The file's content.
    """
    return (
        f"{imports}@lakana.asset(inputs={{'rows': {call}}}, {tail})\n"
        "def m(rows):\n    return rows\n"
    )


_BATCHED_FORM = (
    "input 'rows': batches are written `lakana.batched(\"<table>\", rows=<n>)` or "
    "`lakana.batched(lakana.training_set(...))` with `import lakana`, or `batched(...)` with "
    "`from lakana import batched`; aliases, variables and positional rows are not resolved"
)


def test_a_batched_input_is_read() -> None:
    parsed = _parsed("""
import lakana
@lakana.asset(inputs={"rows": lakana.batched("gold.c", rows=5000), "small": "gold.s"})
def score(rows, small):
    for frame in rows:
        yield frame
""")
    assert parsed.batched == BatchedDecl("rows", 5000)
    assert parsed.yields
    assert parsed.inputs == (("rows", "gold.c"), ("small", "gold.s"))
    assert parsed.references == ("gold.c", "gold.s")


def test_a_batched_input_takes_the_default_rows_and_the_imported_name() -> None:
    parsed = _parsed("""
from lakana import asset, batched
@asset(inputs={"rows": batched("gold.c")})
def score(rows):
    return rows
""")
    assert parsed.batched == BatchedDecl("rows", 100_000)
    assert not parsed.yields
    assert parsed.inputs == (("rows", "gold.c"),)


def test_an_asset_without_batches_has_none() -> None:
    parsed = _parsed(_GOOD)
    assert parsed.batched is None
    assert parsed.yields is False


def test_a_batched_training_set_is_read() -> None:
    parsed = _parsed("""
import lakana
@lakana.asset(
    inputs={
        "train": lakana.batched(
            lakana.training_set(spine="gold.s", features=["gold.f"]), rows=2000
        ),
    },
    output="artifact",
)
def m(train): ...
""")
    assert parsed.batched == BatchedDecl("train", 2000)
    assert parsed.training_sets == (("train", TrainingSetDecl("gold.s", ("gold.f",), None)),)
    assert parsed.inputs == ()
    assert parsed.references == ("gold.s",)


def test_a_batched_training_set_is_checked_as_a_training_set() -> None:
    issues = _issues(
        _with_batched('lakana.batched(lakana.training_set(spine="s", features=["gold.f"]))')
    )
    assert [(i.line, i.message) for i in issues] == [(2, "Training set `rows`: " + _TS_SPINE)]
    issues = _issues(_with_batched('lakana.batched(lakana.training_set("gold.s", ["gold.f"]))'))
    assert [i.message for i in issues] == [_TS_FORM.replace("`train`", "`rows`")]


def test_yield_in_a_nested_function_does_not_count() -> None:
    parsed = _parsed("""
import lakana
@lakana.asset(inputs={"rows": lakana.batched("gold.c")})
def score(rows):
    def inner():
        yield 1
    class Inner:
        def method(self):
            yield 2
    double = lambda: (yield 3)
    def keywords(*, a=1, b):
        yield a
    class K(Base, metaclass=M):
        x = yield
    f = lambda a=1, *, b=2, c: (yield a)
    return rows
""")
    assert parsed.yields is False


@pytest.mark.parametrize(
    "body",
    [
        "    yield rows\n",
        "    yield from rows\n",
        "    if rows is None:\n        return\n    for f in rows:\n        x = yield f\n",
        "    def inner(a=(yield rows)):\n        pass\n",
        "    @(yield rows)\n    def inner():\n        pass\n",
        "    class K(metaclass=(yield rows)):\n        pass\n",
        "    class K((yield rows)):\n        pass\n",
        "    f = lambda *, a=(yield rows): a\n",
        "    f = lambda a=(yield rows): a\n",
        "    async def inner(*, b, a=(yield rows)):\n        pass\n",
    ],
)
def test_yield_in_the_functions_own_scope_counts(body: str) -> None:
    text = "import lakana\n@lakana.asset(inputs={'rows': 'gold.c'})\ndef m(rows):\n" + body
    assert _parsed(text).yields is True


@pytest.mark.parametrize(
    ("imports", "call"),
    [
        ("import lakana\nfrom lakana import batched as b\n", 'b("gold.c")'),
        ("import lakana\n", 'lakana.batched("gold.c", 5000)'),
        ("import lakana\n", 'lakana.batched("gold.c", rows=ROWS)'),
        ("import lakana\n", "lakana.batched(SOURCE)"),
        ("import lakana\n", "lakana.batched()"),
        ("import lakana\n", 'lakana.batched(source="gold.c")'),
        ("import lakana\n", 'lakana.batched("gold.c", other=1)'),
        ("import lakana\n", 'lakana.batched("gold.c", **KW)'),
        ("import lakana\nimport other\n", 'other.batched("gold.c")'),
        ("import lakana\n", 'batched("gold.c")'),
        ("import lakana\nfrom lakana import batched\nbatched = len\n", 'batched("gold.c")'),
        ("import lakana\n", 'lakana.batched(lakana.other("gold.c"))'),
    ],
)
def test_a_batched_input_the_deploy_cannot_read_is_refused_in_words(
    imports: str, call: str
) -> None:
    issues = _issues(_with_batched(call, imports))
    assert [(i.line, i.message) for i in issues] == [(imports.count("\n") + 1, _BATCHED_FORM)]


_SOURCE = (
    'batched() takes a table or view name, such as "gold.customers", lakana.training_set(...), '
    "lakana.scoring_set(...) or lakana.outcome_set(...)"
)


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ('"customers"', _SOURCE),
        ('"gold."', _SOURCE),
        ('"gold/x.c"', _SOURCE),
        ("3", _SOURCE),
        ('["gold.c"]', _SOURCE),
        ('"gold.m@7"', _SOURCE),
        ('"gold.c", rows=999', "rows= must be from 1000 to 1000000, not 999"),
        ('"gold.c", rows=1000001', "rows= must be from 1000 to 1000000, not 1000001"),
        ('"gold.c", rows=-5', "rows= must be from 1000 to 1000000, not -5"),
        ('"gold.c", rows="5000"', "rows= must be from 1000 to 1000000, not '5000'"),
        ('"gold.c", rows=5000.0', "rows= must be from 1000 to 1000000, not 5000.0"),
        ('"gold.c", rows=True', "rows= must be from 1000 to 1000000, not True"),
        ('"gold.c", rows=None', "rows= must be from 1000 to 1000000, not None"),
        (
            '"gold.c", rows=' + "9" * 30,
            "rows= must be from 1000 to 1000000, not a number too large to show",
        ),
    ],
)
def test_a_batched_input_refuses_what_the_sdk_refuses(arguments: str, message: str) -> None:
    issues = _issues(_with_batched(f"lakana.batched({arguments})"))
    assert [(i.line, i.message) for i in issues] == [(2, "input 'rows': " + message)]


def test_a_batched_table_name_is_checked_as_an_input() -> None:
    issues = _issues(_with_batched('lakana.batched("gold. c")'))
    assert [i.message for i in issues] == [
        "input 'rows': a table name part must not have surrounding whitespace"
    ]


def test_two_batched_inputs_are_refused() -> None:
    issues = _issues("""
import lakana
@lakana.asset(inputs={"a": lakana.batched("gold.a"), "b": lakana.batched("gold.b")})
def m(a, b):
    return a
""")
    assert [(i.line, i.message) for i in issues] == [
        (
            3,
            "inputs 'a' and 'b' are both batched; only one input can arrive in batches, read the "
            "others whole",
        )
    ]


_YIELDS_WRITE = (
    'a function that yields batches writes with write="replace" or write="append"; '
    'write="{write}" needs every row at once: return one DataFrame instead'
)


@pytest.mark.parametrize(
    ("tail", "message"),
    [
        ("write='merge', key=['id'], ", _YIELDS_WRITE.format(write="merge")),
        (
            "write='history', key=['id'], kind='dimension', grain='one customer', ",
            _YIELDS_WRITE.format(write="history"),
        ),
        (
            "output='artifact', ",
            "an artifact asset returns one path; it cannot yield. Return the path, or write a "
            "table",
        ),
        (
            "connections=['files'], ",
            "an asset that declares connections returns one DataFrame (the files it read are "
            "recorded with it); it cannot yield",
        ),
    ],
)
def test_a_generator_with_merge_is_refused(tail: str, message: str) -> None:
    text = _with_batched('"gold.c"', tail=tail).replace("return rows", "yield rows")
    issues = _issues(text)
    assert [(i.line, i.message) for i in issues] == [(2, message)]


def test_a_generator_may_append() -> None:
    text = _with_batched('"gold.c"', tail="write='append', watermark='at', ").replace(
        "return rows", "yield rows"
    )
    assert _parsed(text).yields is True


_SCORER = """\
import lakana


@lakana.asset(inputs={"model": MODEL, "rows": ROWS})
def scores(model, rows):
    return rows
"""


def _scorer(model: str = '"gold.churn_model"', rows: str = '"gold.c"') -> str:
    """Write a scoring asset.

    Parameters
    ----------
    model
        The model input's literal.
    rows
        The rows input's literal.

    Returns
    -------
    str
        The file.
    """
    return _SCORER.replace("MODEL", model).replace("ROWS", rows)


def test_a_model_input_is_a_plain_input() -> None:
    parsed = _parsed(_scorer())
    assert parsed.inputs == (("model", "gold.churn_model"), ("rows", "gold.c"))
    assert parsed.model_selectors == ()
    assert parsed.scoring_sets == ()
    assert parsed.predictions is None


def test_a_pinned_model_input_is_read() -> None:
    parsed = _parsed(_scorer('"gold.churn_model@7"'))
    assert parsed.inputs == (("model", "gold.churn_model"), ("rows", "gold.c"))
    assert parsed.model_selectors == (ModelSelector("model", version=7),)
    assert "gold.churn_model" in parsed.references


def test_a_pointer_selector_is_read() -> None:
    parsed = _parsed(_scorer('"gold.churn_model@champion"'))
    assert parsed.inputs == (("model", "gold.churn_model"), ("rows", "gold.c"))
    assert parsed.model_selectors == (ModelSelector("model", act="champion"),)


@pytest.mark.parametrize(
    "value",
    [
        "gold.churn_model@0",
        "gold.m@2147483648",
        "m@7",
        "gold.m@latest",
        "gold.m@Champion",
        "gold.m@a@b",
    ],
)
def test_a_selector_that_is_neither_is_refused_at_deploy(value: str) -> None:
    issues = _issues(_scorer(f'"{value}"'))
    assert [i.message for i in issues] == [
        "input 'model': write a model input as \"<model>@<number>\" for a version or "
        '"<model>@<pointer>" for a pointer, such as "gold.churn_model@7" or '
        f'"gold.churn_model@champion"; {value!r} is neither'
    ]


_SHADOWING = """\
import lakana


@lakana.asset(
    inputs={
        "model": lakana.model_input(
            "gold.churn_model", act="champion", shadow=["challenger", "next"]
        ),
        "rows": "gold.c",
    },
    predictions=PREDICTIONS,
)
def scores(model, rows):
    return rows
"""


def _shadowing(predictions: str = "lakana.prediction_columns()") -> str:
    """Write a scoring asset that shadows two pointers.

    Parameters
    ----------
    predictions
        The literal of `predictions=`.

    Returns
    -------
    str
        The file.
    """
    return _SHADOWING.replace("PREDICTIONS", predictions)


def test_a_model_input_with_shadows_is_read() -> None:
    parsed = _parsed(_shadowing())
    assert parsed.inputs == (("model", "gold.churn_model"), ("rows", "gold.c"))
    assert parsed.model_selectors == (
        ModelSelector("model", act="champion", shadow=("challenger", "next")),
    )
    assert parsed.predictions == PredictionsDecl()
    assert "gold.churn_model" in parsed.references


def test_model_input_and_prediction_columns_from_an_import_are_read() -> None:
    text = (
        "from lakana import asset, model_input, prediction_columns\n\n\n"
        '@asset(inputs={"m": model_input("gold.m", version=3), "rows": "gold.c"}, '
        'predictions=prediction_columns(version="v", act=None, model="m"))\n'
        "def scores(m, rows):\n    return rows\n"
    )
    parsed = _parsed(text)
    assert parsed.model_selectors == (ModelSelector("m", version=3),)
    assert parsed.predictions == PredictionsDecl(version="v", act=None, model="m")


def test_renamed_prediction_columns_are_read() -> None:
    parsed = _parsed(
        _shadowing('lakana.prediction_columns(version="mv", pointer="mp", scored_at=None)')
    )
    assert parsed.predictions == PredictionsDecl(version="mv", pointer="mp", scored_at=None)


@pytest.mark.parametrize(
    ("model", "message"),
    [
        (
            'lakana.model_input("gold.m@7")',
            "input 'model': model_input() takes the model's dotted name without \"@\", such as "
            '"gold.churn_model"; choose a pointer with act= or a version with version=',
        ),
        (
            'lakana.model_input("gold.m", act="champion", version=2)',
            "input 'model': model_input() takes act= or version=, not both: act= names a "
            "pointer, version= one version",
        ),
        (
            'lakana.model_input("gold.m", shadow=["challenger"])',
            "input 'model': shadow= needs act=: name the pointer whose rows are acted on, such "
            'as act="champion"',
        ),
        (
            'lakana.model_input("gold.m", act="champion", shadow=["champion"])',
            "input 'model': pointer 'champion' is named twice; act= and shadow= name each "
            "pointer once",
        ),
        (
            'lakana.model_input("gold.m", act="current")',
            "input 'model': act= 'current' is not a pointer name: use 1 to 32 lowercase "
            "letters, digits and underscores, starting with a letter, such as champion; current "
            "and latest are not allowed",
        ),
        (
            'lakana.model_input("gold.m", version=0)',
            "input 'model': version= must be a whole number from 1 to 2147483647, got 0",
        ),
        (
            'lakana.model_input("gold.m", act="champion", shadow="challenger")',
            "input 'model': shadow= must be a list of pointer names, such as [\"challenger\"]",
        ),
        (
            'lakana.model_input("gold.m", bogus=1)',
            "input 'model': write a model input as `lakana.model_input(\"<model>\", act=..., "
            "shadow=[...])` with `import lakana`, or as `model_input(...)` with `from lakana "
            "import model_input`; aliases, variables and a name given twice are not resolved",
        ),
        (
            'lakana.model_input("gold.m", act=NAME)',
            "input 'model': write a model input as `lakana.model_input(\"<model>\", act=..., "
            "shadow=[...])` with `import lakana`, or as `model_input(...)` with `from lakana "
            "import model_input`; aliases, variables and a name given twice are not resolved",
        ),
        (
            'lakana.model_input("gold.m", name="gold.m")',
            "input 'model': write a model input as `lakana.model_input(\"<model>\", act=..., "
            "shadow=[...])` with `import lakana`, or as `model_input(...)` with `from lakana "
            "import model_input`; aliases, variables and a name given twice are not resolved",
        ),
        (
            'lakana.model_input(act="champion")',
            "input 'model': write a model input as `lakana.model_input(\"<model>\", act=..., "
            "shadow=[...])` with `import lakana`, or as `model_input(...)` with `from lakana "
            "import model_input`; aliases, variables and a name given twice are not resolved",
        ),
        (
            'lakana.model_input("gold.m", "x")',
            "input 'model': write a model input as `lakana.model_input(\"<model>\", act=..., "
            "shadow=[...])` with `import lakana`, or as `model_input(...)` with `from lakana "
            "import model_input`; aliases, variables and a name given twice are not resolved",
        ),
        (
            'lakana.model_input("gold. m", act="champion")',
            "input 'model': a table name part must not have surrounding whitespace",
        ),
        (
            "lakana.model_input(NAME)",
            "input 'model': write a model input as `lakana.model_input(\"<model>\", act=..., "
            "shadow=[...])` with `import lakana`, or as `model_input(...)` with `from lakana "
            "import model_input`; aliases, variables and a name given twice are not resolved",
        ),
    ],
)
def test_a_model_input_is_refused_with_the_sdks_words(model: str, message: str) -> None:
    assert [i.message for i in _issues(_scorer(model))] == [message]


@pytest.mark.parametrize(
    ("predictions", "message"),
    [
        (
            "lakana.prediction_columns(version=None, pointer=None, act=None, scored_at=None)",
            "prediction_columns() leaves every column out; remove predictions= instead",
        ),
        (
            'lakana.prediction_columns(version="act")',
            "prediction_columns() names two columns 'act'; give each its own name",
        ),
        (
            "lakana.prediction_columns(version=3)",
            "version= must be a column name or None, got int",
        ),
        (
            'lakana.prediction_columns(model="rows")',
            "input 'model' shadows a pointer, but the rows come from input 'rows'; shadow only "
            "the model input predictions= names",
        ),
        (
            'lakana.prediction_columns(model="other")',
            "predictions: model= names 'other', which is not an input of this asset; name the "
            "model input the rows come from",
        ),
        (
            "lakana.prediction_columns(act=None)",
            "input 'model' shadows challenger, next, so its rows need the columns that tell the "
            "pointers apart: add predictions=lakana.prediction_columns() and keep its version, "
            "pointer and act columns",
        ),
        ('"columns"', "predictions= takes lakana.prediction_columns(...)"),
        (
            'lakana.prediction_columns(bogus="x")',
            "predictions= is written `lakana.prediction_columns(...)` with `import lakana`, or "
            "`prediction_columns(...)` with `from lakana import prediction_columns`; aliases, "
            "variables and positional arguments are not resolved",
        ),
        (
            "prediction_columns()",
            "predictions= is written `lakana.prediction_columns(...)` with `import lakana`, or "
            "`prediction_columns(...)` with `from lakana import prediction_columns`; aliases, "
            "variables and positional arguments are not resolved",
        ),
    ],
)
def test_predictions_are_refused_with_the_sdks_words(predictions: str, message: str) -> None:
    assert [i.message for i in _issues(_shadowing(predictions))] == [message]


def test_predictions_of_an_asset_with_two_model_inputs_must_name_one() -> None:
    text = (
        "import lakana\n\n\n"
        '@lakana.asset(inputs={"a": lakana.model_input("gold.m", act="champion"), '
        '"b": lakana.model_input("gold.n", version=2)}, '
        "predictions=lakana.prediction_columns())\n"
        "def scores(a, b):\n    return b\n"
    )
    assert [i.message for i in _issues(text)] == [
        "predictions: this asset reads 2 models; name the one its rows come from with "
        "lakana.prediction_columns(model=...)"
    ]


def test_shadows_without_predictions_are_refused() -> None:
    text = _SHADOWING.replace("    predictions=PREDICTIONS,\n", "")
    assert [i.message for i in _issues(text)] == [
        "input 'model' shadows challenger, next, so its rows need the columns that tell the "
        "pointers apart: add predictions=lakana.prediction_columns() and keep its version, "
        "pointer and act columns"
    ]


def test_predictions_on_an_artifact_are_refused() -> None:
    text = (
        "import lakana\n\n\n"
        '@lakana.asset(output="artifact", predictions=lakana.prediction_columns())\n'
        "def blob():\n    return b''\n"
    )
    assert "argument 'predictions' does not apply to an artifact asset; remove it" in [
        i.message for i in _issues(text)
    ]


def test_a_scoring_set_is_read() -> None:
    parsed = _parsed(
        _scorer(rows='lakana.scoring_set(spine="gold.customers", model="model", time="as_of")')
    )
    assert parsed.inputs == (("model", "gold.churn_model"),)
    assert parsed.scoring_sets == (("rows", ScoringSetDecl("gold.customers", "model", "as_of")),)
    assert parsed.references == ("gold.churn_model", "gold.customers")


def test_a_batched_scoring_set_is_read() -> None:
    parsed = _parsed(
        _scorer(
            rows='lakana.batched(lakana.scoring_set(spine="gold.customers", model="model"), '
            "rows=5000)"
        )
    )
    assert parsed.scoring_sets == (("rows", ScoringSetDecl("gold.customers", "model")),)
    assert parsed.batched == BatchedDecl("rows", 5000)


def test_a_scoring_set_from_an_import_is_read() -> None:
    text = (
        "from lakana import asset, scoring_set\n\n\n"
        '@asset(inputs={"model": "gold.m", "rows": scoring_set(spine="gold.c", model="model")})\n'
        "def scores(model, rows):\n    return rows\n"
    )
    assert _parsed(text).scoring_sets == (("rows", ScoringSetDecl("gold.c", "model")),)


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (
            'lakana.scoring_set(spine="gold.c", model="other")',
            'model= names the parameter of the model input, such as model="model"; '
            "'other' is not an input of this asset",
        ),
        (
            'lakana.scoring_set(spine="c", model="model")',
            "input 'rows': spine= must name a table or view, such as \"gold.churn_spine\"",
        ),
        (
            'lakana.scoring_set(spine="gold.c", model="model", time="")',
            "input 'rows': time= must not be empty; name the spine's column that holds each "
            "row's time, or leave time= out to score every row as of the run's time",
        ),
        *(
            (
                call,
                "input 'rows': write a scoring set as `lakana.scoring_set(spine=..., model=...)` "
                "with `import lakana`, or as `scoring_set(...)` with `from lakana import "
                "scoring_set`; aliases, variables and positional arguments are not resolved",
            )
            for call in (
                'lakana.scoring_set(spine="gold.c", model="model", other=1)',
                'lakana.scoring_set(spine=SPINE, model="model")',
                'lakana.scoring_set(spine="gold.c")',
                'lakana.batched(lakana.scoring_set(spine="gold.c"))',
            )
        ),
        (
            'lakana.scoring_set("gold.c", model="model")',
            "input 'rows': write a scoring set as `lakana.scoring_set(spine=..., model=...)` with "
            "`import lakana`, or as `scoring_set(...)` with `from lakana import scoring_set`; "
            "aliases, variables and positional arguments are not resolved",
        ),
    ],
)
def test_a_malformed_scoring_set_is_refused(rows: str, message: str) -> None:
    issues = _issues(_scorer(rows=rows))
    assert message in [i.message for i in issues]


_OUTCOME_FORM = (
    "input 'rows': write an outcome set as `lakana.outcome_set(spine=..., outcome=..., "
    'within="30d")` with `import lakana`, or as `outcome_set(...)` with `from lakana import '
    "outcome_set`; aliases, variables and positional arguments are not resolved"
)


def _evaluation(rows: str, imports: str = "import lakana\n") -> str:
    """Write an evaluation asset whose one input `rows` is the given literal.

    Parameters
    ----------
    rows
        The input's literal.
    imports
        The file's imports.

    Returns
    -------
    str
        The file.
    """
    return (
        f"{imports}\n\n@lakana.asset(inputs={{'rows': {rows}}})\n"
        "def result(rows):\n    return rows\n"
    )


def test_an_outcome_set_is_read_with_both_tables_as_references() -> None:
    parsed = _parsed(
        _evaluation(
            'lakana.outcome_set(spine="gold.scores", outcome="gold.fact_outcome", within="30d", '
            'columns=["churned"])'
        )
    )
    assert parsed.outcome_sets == (
        (
            "rows",
            OutcomeSetDecl(
                spine="gold.scores",
                outcome="gold.fact_outcome",
                within="30d",
                columns=("churned",),
            ),
        ),
    )
    assert parsed.references == ("gold.fact_outcome", "gold.scores")
    assert parsed.inputs == ()


def test_an_outcome_set_from_an_import_is_read_and_a_rebound_name_is_not() -> None:
    imported = (
        "import lakana\nfrom lakana import outcome_set\n",
        'outcome_set(spine="gold.s", outcome="gold.o", at="day")',
    )
    parsed = _parsed(_evaluation(imported[1], imported[0]))
    assert parsed.outcome_sets == (
        ("rows", OutcomeSetDecl(spine="gold.s", outcome="gold.o", at="day")),
    )
    rebound = imported[0] + "outcome_set = print\n"
    assert _OUTCOME_FORM in [i.message for i in _issues(_evaluation(imported[1], rebound))]


@pytest.mark.parametrize(
    "rows",
    [
        'lakana.outcome_set("gold.s", outcome="gold.o", within="1d")',
        'lakana.outcome_set(spine="gold.s", within="1d")',
        'lakana.outcome_set(spine="gold.s", outcome="gold.o", within=WITHIN)',
        'lakana.outcome_set(spine="gold.s", outcome="gold.o", within="1d", other=1)',
        'os(spine="gold.s", outcome="gold.o", within="1d")',
        'other.outcome_set(spine="gold.s", outcome="gold.o", within="1d")',
        'lakana.batched(lakana.outcome_set(spine="gold.s", within="1d"))',
    ],
)
def test_an_outcome_set_deploy_cannot_read_is_refused(rows: str) -> None:
    imports = "import lakana\nfrom lakana import outcome_set as os\n"
    issues = _issues(_evaluation(rows, imports))
    assert [(i.message, i.code) for i in issues] == [(_OUTCOME_FORM, "outcome_set_invalid")]
