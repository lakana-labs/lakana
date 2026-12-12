"""Deploy discovery and the task harness agree on which function is the asset.

Deploy finds a file's asset function with `ast`, without running the file
(`lakana_core.projects.python_assets`). The harness finds it again inside the
task process, after importing the file (`lakana.runner`). The two are separate
code in separate packages, and they must not drift: a file that deploys must
be runnable, and the harness must never run a function deploy did not pick.

Every source below goes through both. The rule this module pins:

- a source discovery **accepts** is selected by the harness, at the same
  line, and its body runs;
- a source discovery **refuses** for the shape of its decorator or the place
  of its function is never run by the harness;
- a source that only *running* it can tell apart (the function's name is rebound
  after it is defined) deploys, and the harness refuses it: it fails
  closed, it never runs the other function.
"""

from __future__ import annotations

import inspect
import sys
import types
from pathlib import Path
from typing import Any, cast

import pytest

from lakana import _model_formats as sdk_formats
from lakana import assets as sdk_assets
from lakana import ml as sdk_ml
from lakana import runner
from lakana.assets import ASSET_ATTRIBUTE
from lakana_core.batches import DEFAULT_BATCH_ROWS, MAX_BATCH_ROWS, MIN_BATCH_ROWS
from lakana_core.connections.kinds import NAME
from lakana_core.ml import formats as core_formats
from lakana_core.ml import record as core_record
from lakana_core.projects import asset_model, model_selectors
from lakana_core.projects import outcome_sets as core_outcomes
from lakana_core.projects.asset_model import (
    EVOLVE_NEEDS_REPLACE,
    FEATURE_KEY_NONE,
    FEATURE_NEEDS_KEY,
    FEATURE_NEEDS_TIME,
    FEATURE_NO_MERGE,
    HISTORY_KINDS,
    HISTORY_NEEDS_DIMENSION,
    MAX_CONNECTIONS,
    MAX_FEATURE_NAMES,
    MAX_FEATURE_TABLES,
    MAX_KEEP_VERSIONS,
    MODEL_KINDS,
    TIME_IN_KEY,
    TIME_KINDS,
    TIME_NEEDS_KIND,
    TIME_WITH_HISTORY,
    WRITE_CHOICES,
    BatchedDecl,
    ModelSelector,
    OutcomeSetDecl,
    ParsedAsset,
    PredictionsDecl,
    ScoringSetDecl,
    TrainingSetDecl,
    key_issues,
)
from lakana_core.projects.deploys import ARTIFACT_PARAMETER, _artifact_parameter_issues
from lakana_core.projects.discovery import DiscoveredAsset
from lakana_core.projects.point_in_time import MAX_WITHIN
from lakana_core.projects.project_config import (
    POINTER_PATTERN,
    RESERVED_POINTERS,
    AssetDefaults,
    normalize_source,
)
from lakana_core.projects.python_assets import parse_python_asset

_PATH = "assets/gold/scores.py"
_RAN = "the asset function ran"

_PLAIN = f"""\
from lakana import asset


@asset()
def scores():
    return {_RAN!r}
"""

_ARTIFACT = _PLAIN.replace("@asset()", '@asset(output="artifact", keep_versions=2)')

_MODULE_FORM = f"""\
import lakana


@lakana.asset(inputs={{"clean": "silver.clean"}})
def scores(clean):
    return {_RAN!r}
"""

_DECORATOR_OVER_SEVERAL_LINES = f"""\
import functools

from lakana import asset


@functools.cache
def helper():
    return 1


@asset(
    inputs={{"clean": "silver.clean", "other": "bronze.staging.other"}},
    description="Scores.",
)
def scores(clean, other):
    return {_RAN!r}
"""

_NESTED_SECOND_IN_IF = f"""\
from lakana import asset


@asset()
def scores():
    return {_RAN!r}


if True:

    @asset()
    def other():
        return "the wrong function ran"
"""

_NESTED_SECOND_IN_CLASS_AND_FUNCTION = f"""\
from lakana import asset


class Holder:
    @asset()
    def method():
        return "the wrong function ran"


def factory():
    @asset()
    def inner():
        return "the wrong function ran"

    return inner


made = factory()


@asset()
def scores():
    return {_RAN!r}
"""

_TRAINING_SET = f"""\
import lakana


@lakana.asset(inputs={{"train": lakana.training_set(ARGS), "other": "gold.o"}}, output="artifact")
def scores(train, other):
    return {_RAN!r}
"""
"""An artifact asset whose input `train` is a training set; ARGS stands for its arguments."""

_ACCEPTED = {
    "plain": _PLAIN,
    "artifact-asset": _ARTIFACT,
    "with-connections": _PLAIN.replace("@asset()", '@asset(connections=["crm-db", "files"])'),
    "module-form": _MODULE_FORM,
    "byte-order-mark": "﻿" + _PLAIN,
    "crlf": _PLAIN.replace("\n", "\r\n"),
    "decorator-over-several-lines": _DECORATOR_OVER_SEVERAL_LINES,
    "second-decorated-function-in-an-if": _NESTED_SECOND_IN_IF,
    "second-decorated-functions-in-a-class-and-a-function": _NESTED_SECOND_IN_CLASS_AND_FUNCTION,
    "feature-table": _PLAIN.replace(
        "@asset()",
        '@asset(kind="feature", grain="One row per customer and day.", key="customer_id", '
        'time="day")',
    ),
    "training-set": _TRAINING_SET.replace(
        "ARGS", 'spine="gold.s", features=["gold.f", "gold.g.x"]'
    ),
    "training-set-imported-name": _TRAINING_SET.replace(
        "import lakana\n", "import lakana\nfrom lakana import training_set\n"
    ).replace("lakana.training_set(ARGS)", 'training_set(spine="gold.s", features=("gold.f",))'),
}

_REFUSED = {
    "no-asset": "def scores():\n    return 1\n",
    "bare-decorator": f"from lakana import asset\n\n\n@asset\ndef scores():\n    return {_RAN!r}\n",
    "two-assets": _PLAIN + f"\n\n@asset()\ndef more():\n    return {_RAN!r}\n",
    "aliased-name": (
        f"from lakana import asset as make\n\n\n@make()\ndef scores():\n    return {_RAN!r}\n"
    ),
    "aliased-module": (
        f"import lakana as lk\n\n\n@lk.asset()\ndef scores():\n    return {_RAN!r}\n"
    ),
    "re-exported-decorator": (
        f"import lakana\n\nasset = lakana.asset\n\n\n@asset()\ndef scores():\n    return {_RAN!r}\n"
    ),
    "stacked-decorator-above": (
        "import functools\n\nfrom lakana import asset\n\n\n"
        f"@functools.cache\n@asset()\ndef scores():\n    return {_RAN!r}\n"
    ),
    "stacked-decorator-below": (
        "from lakana import asset\n\n\ndef noisy(function):\n    return function\n\n\n"
        f"@asset()\n@noisy\ndef scores():\n    return {_RAN!r}\n"
    ),
    "two-asset-decorators": (
        f"from lakana import asset\n\n\n@asset()\n@asset()\ndef scores():\n    return {_RAN!r}\n"
    ),
    "only-in-an-if": (
        "from lakana import asset\n\n\nif True:\n\n"
        f"    @asset()\n    def scores():\n        return {_RAN!r}\n"
    ),
    "only-in-a-class": (
        "from lakana import asset\n\n\nclass Holder:\n"
        f"    @asset()\n    def scores():\n        return {_RAN!r}\n"
    ),
    "only-in-a-function": (
        "from lakana import asset\n\n\ndef factory():\n"
        f"    @asset()\n    def scores():\n        return {_RAN!r}\n\n"
        "    return scores\n\n\nscores = factory()\n"
    ),
    "async": f"from lakana import asset\n\n\n@asset()\nasync def scores():\n    return {_RAN!r}\n",
    "does-not-parse": "from lakana import asset\n\n\n@asset(\ndef scores():\n    return 1\n",
    # The name is rebound before the decorator is used (#51): discovery follows the rebinding.
    "decorator-replaced-before-use": (
        "from lakana import asset\n\n\ndef asset(**arguments):\n"
        "    return lambda function: function\n\n\n"
        f"@asset()\ndef scores():\n    return {_RAN!r}\n"
    ),
    "decorator-assigned-before-use": (
        "from lakana import asset\n\nasset = print\n\n\n"
        f"@asset()\ndef scores():\n    return {_RAN!r}\n"
    ),
}

_ONLY_RUNNING_TELLS = {
    "name-rebound-to-another-function": _PLAIN
    + '\n\ndef other():\n    return "the wrong function ran"\n\n\nscores = other\n',
    "function-defined-again": _PLAIN + '\n\ndef scores():\n    return "the wrong function ran"\n',
}


def _discovered(source: str) -> ParsedAsset | None:
    """Run deploy discovery on a source.

    Parameters
    ----------
    source
        The asset file's text.

    Returns
    -------
    ParsedAsset or None
        The parsed asset, or `None` when discovery refuses the file.
    """
    text = normalize_source(source)  # what `discover` hands over: no BOM, LF line ends
    parsed = parse_python_asset(
        DiscoveredAsset(path=_PATH, table="gold.scores", text=text, kind="python"),
        AssetDefaults(),
    )
    return parsed if isinstance(parsed, ParsedAsset) else None


def _harness(source: str, root: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[int | None, object]:
    """Let the harness select the file's asset function, and call what it selects.

    Parameters
    ----------
    source
        The asset file's text.
    root
        An empty directory standing in for the unpacked code.
    monkeypatch
        Restores `sys.modules` after the file was imported.

    Returns
    -------
    tuple
        The line of the selected function's decorator and what the function
        returned; ``(None, <the exception>)`` when the harness selected
        nothing or the call failed.
    """
    file = root / _PATH
    file.parent.mkdir(parents=True)
    file.write_bytes(source.encode("utf-8"))
    monkeypatch.setitem(sys.modules, runner._MODULE_NAME, None)
    try:
        function = runner._load(root, _PATH)
        assert isinstance(function, types.FunctionType)
        spec = getattr(function, ASSET_ATTRIBUTE)
        result = function(**dict.fromkeys(spec.inputs, 0))
    except Exception as exc:
        return None, exc
    if inspect.iscoroutine(result):
        result.close()  # selected and called: that counts as run, though the body did not start
    return function.__code__.co_firstlineno, result


_HUGE = "9" * 4000

_ARGUMENT_CASES: dict[str, str] = {
    "label": 'label="Scores"',
    "label-two-lines": 'label="a\\nb"',
    "label-long": 'label="' + "x" * 101 + '"',
    "columns-long-form": 'columns={"c": {"label": "C", "description": "the c"}}',
    "columns-empty-long-form": 'columns={"c": {}}',
    "columns-bad-key": 'columns={"c": {"lable": "C"}}',
    "columns-long-description-bidi": 'columns={"c": {"description": "a\\u202eb"}}',
    "columns-short-description-bidi": 'columns={"c": "a\\u202eb"}',
    "columns-long-description-blank": 'columns={"c": {"description": " "}}',
    "output-table": 'output="table"',
    "output-artifact": 'output="artifact"',
    "output-model": 'output="model"',
    "output-model-keep-versions": 'output="model", keep_versions=2',
    "output-model-kind": 'output="model", kind="feature"',
    "output-other-string": 'output="models"',
    "output-number": "output=3",
    "output-variable": "output=KIND",
    "output-f-string": 'output=f"{KIND}"',
    "output-none": "output=None",
    "output-huge": f"output={_HUGE}",
    "output-huge-negative": f"output=-{_HUGE}",
    "keep-versions-without-artifact": "keep_versions=2",
    "keep-versions-on-table": 'output="table", keep_versions=2',
    "keep-versions-none": 'output="artifact", keep_versions=None',
    "keep-versions-one": 'output="artifact", keep_versions=1',
    "keep-versions-zero": 'output="artifact", keep_versions=0',
    "keep-versions-negative": 'output="artifact", keep_versions=-1',
    "keep-versions-bool": 'output="artifact", keep_versions=True',
    "keep-versions-float": 'output="artifact", keep_versions=2.0',
    "keep-versions-string": 'output="artifact", keep_versions="2"',
    "keep-versions-the-largest": 'output="artifact", keep_versions=2147483647',
    "keep-versions-one-too-many": 'output="artifact", keep_versions=2147483648',
    "keep-versions-huge": f'output="artifact", keep_versions={_HUGE}',
    "keep-versions-huge-negative": f'output="artifact", keep_versions=-{_HUGE}',
    "keep-versions-huge-on-table": f"keep_versions={_HUGE}",
    "artifact-with-materialize": 'output="artifact", materialize="table"',
    "artifact-with-columns": 'output="artifact", columns={"a": "b"}',
    "table-with-materialize": 'materialize="table"',
    "decimals-float": 'decimals="float"',
    "decimals-exact": 'decimals="exact"',
    "decimals-exact-on-artifact": 'output="artifact", decimals="exact"',
    "decimals-other-string": 'decimals="fixed"',
    "decimals-wrong-case": 'decimals="Exact"',
    "decimals-number": "decimals=3",
    "decimals-bool": "decimals=True",
    "decimals-none": "decimals=None",
    "decimals-huge": f"decimals={_HUGE}",
    "decimals-variable": "decimals=KIND",
    "connections-two": 'connections=["crm-db", "files"]',
    "connections-empty": "connections=[]",
    "connections-tuple": 'connections=("crm-db",)',
    "connections-none": "connections=None",
    "connections-sixteen": "connections=[" + ", ".join(f'"c{i}"' for i in range(16)) + "]",
    "connections-seventeen": "connections=[" + ", ".join(f'"c{i}"' for i in range(17)) + "]",
    "connections-a-string": 'connections="crm-db"',
    "connections-a-dict": 'connections={"crm-db": "x"}',
    "connections-repeated": 'connections=["crm-db", "crm-db"]',
    "connections-upper-case": 'connections=["CRM"]',
    "connections-leading-digit": 'connections=["1db"]',
    "connections-too-long": 'connections=["' + "a" * 64 + '"]',
    "connections-longest": 'connections=["' + "a" * 63 + '"]',
    "connections-trailing-newline": 'connections=["crm-db\\n"]',
    "connections-underscore": 'connections=["crm_db"]',
    "write-replace": 'write="replace"',
    "write-append": 'write="append", watermark="ts"',
    "write-merge": 'write="merge", key=["id"]',
    "write-merge-composite-with-watermark": 'write="merge", key=["id", "region"], watermark="u"',
    "write-other-string": 'write="upsert"',
    "write-number": "write=3",
    "write-none": "write=None",
    "write-append-without-watermark": 'write="append"',
    "write-append-with-key": 'write="append", watermark="ts", key=["id"]',
    "write-merge-without-key": 'write="merge"',
    "write-merge-empty-key": 'write="merge", key=[]',
    "write-replace-with-key": 'write="replace", key=["id"]',
    "watermark-alone": 'watermark="ts"',
    "key-alone": 'key=["id"]',
    "key-repeated": 'write="merge", key=["id", "id"]',
    "key-a-string": 'write="merge", key="id"',
    "key-tuple": 'write="merge", key=("id",)',
    "key-unsafe": 'write="merge", key=["i\\u200bd"]',
    "watermark-unsafe": 'write="append", watermark="t\\u2028s"',
    "evolve-schema-true": "evolve_schema=True",
    "evolve-schema-false": "evolve_schema=False",
    "evolve-schema-none": "evolve_schema=None",
    "evolve-schema-string": 'evolve_schema="yes"',
    "evolve-schema-number": "evolve_schema=1",
    "evolve-schema-on-replace": 'write="replace", evolve_schema=True',
    "evolve-schema-on-append": 'write="append", watermark="ts", evolve_schema=True',
    "evolve-schema-off-on-append": 'write="append", watermark="ts", evolve_schema=False',
    "evolve-schema-on-merge": 'write="merge", key=["id"], evolve_schema=True',
    "evolve-schema-on-artifact": 'output="artifact", evolve_schema=True',
    "evolve-schema-off-on-artifact": 'output="artifact", evolve_schema=False',
    "watermark-a-list": "write=\"append\", watermark=['ts']",
    "kind-fact-complete": 'kind="fact", grain="One row per order.", key="id"',
    "kind-fact-no-grain": 'kind="fact", key="id"',
    "kind-unknown": 'kind="cube"',
    "kind-dimension-key-none": 'kind="dimension", grain="g", key="none"',
    "key-none-without-kind": 'key="none"',
    "key-nine-columns": 'key=["a","b","c","d","e","f","g","h","i"]',
    "grain-two-lines": 'grain="a\\nb"',
    "grain-bell": 'grain="a\\x07b"',
    "grain-tab": 'grain="a\\tb"',
    "grain-bidi-override": 'grain="a\\u202eb"',
    "references-short": 'references={"store_id": "gold.dim_store"}',
    "references-no-namespace": 'references={"store_id": "dim_store"}',
    "references-bad-column": 'references={"a/b": "gold.dim_store"}',
    "references-dotted-column": 'references={"a.b": "gold.dim_store"}',
    "references-slash-in-target": 'references={"x": "gold.a/b"}',
    "references-newline-in-target": 'references={"x": "gold.a\\nb"}',
    "references-bell-in-target": 'references={"x": "gold.a\\x07b"}',
    "references-bidi-in-target": 'references={"x": "gold.a\\u202eb"}',
    "references-dot-dot-in-target": 'references={"x": "gold..dim_store"}',
    "references-long-form-dot-dot": 'references={"x": "gold.dim_store.."}',
    "references-empty-column": 'references={"": "gold.dim_store"}',
    "key-empty-string": 'key=""',
    "key-empty-column": 'write="merge", key=[""]',
    "key-none-on-merge": 'write="merge", key="none"',
    "key-nine-columns-on-merge": 'write="merge", key=["a","b","c","d","e","f","g","h","i"]',
    "checks-unknown-family": 'checks={"rows": "warn"}',
    "checks-bad-mode": 'checks={"key": "loud"}',
    "checks-without-key": 'checks={"key": "warn"}',
    "measures-on-a-fact": 'kind="fact", grain="g", key="none", '
    'measures={"m": {"aggregation": "sum", "unit": "count"}}',
    "measures-on-a-dimension": 'kind="dimension", grain="g", key="id", '
    'measures={"m": {"aggregation": "sum", "unit": "count"}}',
    "measures-without-a-kind": 'measures={"m": {"aggregation": "sum", "unit": "count"}}',
    "measures-on-a-key-column": 'kind="fact", grain="g", key="m", '
    'measures={"m": {"aggregation": "sum", "unit": "count"}}',
    "checks-measures-without-measures": 'kind="fact", grain="g", key="none", '
    'checks={"measures": "warn"}',
    "measures-on-artifact": 'output="artifact", '
    'measures={"m": {"aggregation": "sum", "unit": "count"}}',
    "write-on-artifact": 'output="artifact", write="append", watermark="ts"',
    "key-on-artifact": 'output="artifact", key=["id"]',
    "replace-and-empty-key-on-artifact": 'output="artifact", write="replace", key=[]',
    "materialize-incremental": 'materialize="incremental"',
    "health-off": 'health="off"',
    "health-mapping": 'health={"volume": "block", "range": {"price": "off"}}',
    "health-unknown-signal": 'health={"rows": "warn"}',
    "health-bad-effect": 'health={"volume": "loud"}',
    "health-freshness-block": 'health={"freshness": "block"}',
    "health-columns-on-volume": 'health={"volume": {"x": "off"}}',
    "health-on-artifact": 'output="artifact", health="off"',
    "health-drift": 'health={"drift": "warn"}',
    "drift-off": 'drift="off"',
    "drift-false": "drift=False",
    "drift-true": "drift=True",
    "drift-columns": 'drift={"columns": ["amount"], "every": "6h", "threshold": 0.3, '
    '"reference": "2026-11-01"}',
    "drift-all": 'drift={"columns": "all", "every": 86400}',
    "drift-unknown-key": 'drift={"columns": ["a"], "sample": 10}',
    "drift-no-columns": 'drift={"every": "1h"}',
    "drift-columns-text": 'drift={"columns": "amount"}',
    "drift-columns-twice": 'drift={"columns": ["a", "a"]}',
    "drift-bad-every": 'drift={"columns": ["a"], "every": "5m"}',
    "drift-bad-threshold": 'drift={"columns": ["a"], "threshold": 3}',
    "drift-bad-reference": 'drift={"columns": ["a"], "reference": "last week"}',
    "drift-by-three": 'drift={"columns": ["a"], "by": ["a", "b", "c"]}',
    "drift-on-artifact": 'output="artifact", drift="off"',
    "feature-with-time": 'kind="feature", grain="g", key="id", time="day"',
    "feature-with-history": 'kind="feature", grain="g", key="id", write="history"',
    "feature-with-time-and-append": 'kind="feature", grain="g", key="id", time="day", '
    'write="append", watermark="day"',
    "feature-without-time": 'kind="feature", grain="g", key="id"',
    "feature-key-none": 'kind="feature", grain="g", key="none", time="day"',
    "feature-without-key": 'kind="feature", grain="g", time="day"',
    "feature-time-in-key": 'kind="feature", grain="g", key=["id", "day"], time="day"',
    "feature-time-in-key-other-case": 'kind="feature", grain="g", key=["id", "Day"], time="day"',
    "feature-time-with-history": 'kind="feature", grain="g", key="id", time="day", write="history"',
    "feature-time-with-merge": 'kind="feature", grain="g", key="id", time="day", write="merge"',
    "fact-with-time": 'kind="fact", grain="g", key="id", time="day"',
    "fact-time-in-key": 'kind="fact", grain="g", key=["id", "day"], time="day"',
    "fact-time-with-merge": 'kind="fact", grain="g", key="id", time="day", write="merge"',
    "time-on-a-dimension": 'kind="dimension", grain="g", key="id", time="day"',
    "time-without-kind": 'time="day"',
    "time-number": "time=3",
    "time-empty": 'time=""',
    "time-unsafe": 'kind="fact", grain="g", key="id", time="d\\u200bay"',
    "time-on-artifact": 'output="artifact", time="day"',
}


def _call(source: str) -> str | None:
    """Run the decorator of a source at run time, as the harness's import does.

    Parameters
    ----------
    source
        The asset file's text.

    Returns
    -------
    str or None
        The `ValueError` text, or `None` when the decorator accepts its arguments.
    """
    try:
        exec(compile(source, _PATH, "exec"), {"KIND": "artifact", "__name__": "parity"})  # nosec B102 -- the test's own literal
    except ValueError as exc:
        return str(exc)
    return None


def test_the_connection_rules_are_the_same_in_core_and_the_sdk() -> None:
    assert sdk_assets.CONNECTION_NAME.pattern == NAME.pattern
    assert sdk_assets.MAX_CONNECTIONS == MAX_CONNECTIONS == 16
    plain = _discovered(_PLAIN)
    assert plain is not None
    assert plain.connections == sdk_assets.AssetSpec.__dataclass_fields__["connections"].default
    declared = _discovered(_PLAIN.replace("@asset()", '@asset(connections=["crm-db"])'))
    assert declared is not None
    assert declared.connections == ("crm-db",)


def test_the_write_choices_and_defaults_are_the_same_in_core_and_the_sdk() -> None:
    assert sdk_assets.WRITE_CHOICES == WRITE_CHOICES == ("replace", "append", "merge", "history")
    fields = sdk_assets.AssetSpec.__dataclass_fields__
    assert (fields["write"].default, fields["key"].default, fields["watermark"].default) == (
        "replace",
        (),
        None,
    )
    merged = _discovered(
        _PLAIN.replace("@asset()", '@asset(write="merge", key=["id"], watermark="u")')
    )
    assert merged is not None
    assert (merged.metadata.write, merged.metadata.key, merged.metadata.watermark) == (
        "merge",
        ("id",),
        "u",
    )


def test_the_decorator_records_the_write_model_on_its_spec() -> None:
    namespace: dict[str, object] = {"__name__": "parity"}
    source = _PLAIN.replace("@asset()", '@asset(write="merge", key=["id", "region"])')
    exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
    spec = getattr(namespace["scores"], ASSET_ATTRIBUTE)
    assert (spec.write, spec.key, spec.watermark) == ("merge", ("id", "region"), None)


def test_the_evolve_schema_rule_reads_the_same_in_core_and_the_sdk() -> None:
    assert sdk_assets.EVOLVE_NEEDS_REPLACE == EVOLVE_NEEDS_REPLACE
    assert sdk_assets.AssetSpec.__dataclass_fields__["evolve_schema"].default is False
    refusal = _call(
        _PLAIN.replace("@asset()", '@asset(write="merge", key=["id"], evolve_schema=True)')
    )
    assert refusal == EVOLVE_NEEDS_REPLACE


def test_the_retention_bound_is_the_same_in_core_and_the_sdk() -> None:
    assert MAX_KEEP_VERSIONS == sdk_assets.MAX_KEEP_VERSIONS == 2**31 - 1


def test_the_decimals_modes_and_default_are_the_same_in_core_and_the_sdk() -> None:
    assert sdk_assets.DECIMALS_MODES == ("float", "exact")
    for mode in sdk_assets.DECIMALS_MODES:
        parsed = _discovered(_PLAIN.replace("@asset()", f'@asset(decimals="{mode}")'))
        assert parsed is not None
        assert parsed.decimals == mode
    plain = _discovered(_PLAIN)
    assert plain is not None
    assert plain.decimals == sdk_assets.AssetSpec.__dataclass_fields__["decimals"].default


@pytest.mark.parametrize("name", sorted(_ARGUMENT_CASES))
def test_deploy_and_the_decorator_accept_and_refuse_the_same_arguments(name: str) -> None:
    """The rules for the decorator's arguments exist twice (core, SDK); they must agree."""
    source = _PLAIN.replace("@asset()", f"@asset({_ARGUMENT_CASES[name]})")
    deploy_accepts = _discovered(source) is not None
    refusal = _call(source)
    # Values deploy reads as non-literals (variables, f-strings) can only be refused by
    # deploy; at run time the name resolves, so only literals are compared.
    if name in ("output-variable", "output-f-string", "decimals-variable"):
        assert not deploy_accepts
        return
    assert deploy_accepts == (refusal is None), refusal
    if refusal is not None:
        assert "9999" not in refusal


_BOTH_REFUSE = (
    "columns-long-description-bidi",
    "columns-short-description-bidi",
    "references-newline-in-target",
    "references-bell-in-target",
    "references-bidi-in-target",
    "references-dot-dot-in-target",
    "references-long-form-dot-dot",
    "references-empty-column",
    "key-empty-string",
    "key-empty-column",
    "key-none-on-merge",
    "key-nine-columns",
    "key-nine-columns-on-merge",
)
"""Cases that must be refused, not merely agreed on: an unsafe or empty name, `none` on a merge,
a key of more than 8 columns, a merge's included."""


@pytest.mark.parametrize("name", _BOTH_REFUSE)
def test_deploy_and_the_decorator_both_refuse(name: str) -> None:
    source = _PLAIN.replace("@asset()", f"@asset({_ARGUMENT_CASES[name]})")
    assert _discovered(source) is None
    refusal = _call(source)
    assert refusal is not None
    assert "\n" not in refusal and "\x07" not in refusal and "\u202e" not in refusal


@pytest.mark.parametrize("name", ["key-nine-columns", "key-nine-columns-on-merge"])
def test_deploy_and_the_decorator_refuse_a_long_key_with_one_text(name: str) -> None:
    """A merge key has the 8-column cap too; both sides say how to fix it in the same words."""
    source = _PLAIN.replace("@asset()", f"@asset({_ARGUMENT_CASES[name]})")
    assert _call(source) == key_issues(tuple("abcdefghi"))[0]


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_a_source_discovery_accepts_is_the_function_the_harness_runs(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _ACCEPTED[name]
    parsed = _discovered(source)
    assert parsed is not None, "discovery refuses a source this test lists as accepted"
    line, result = _harness(source, tmp_path, monkeypatch)
    assert result == _RAN
    assert line == parsed.block_line


@pytest.mark.parametrize("name", sorted(_REFUSED))
def test_a_source_discovery_refuses_is_never_run_by_the_harness(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _REFUSED[name]
    assert _discovered(source) is None, "discovery accepts a source this test lists as refused"
    line, result = _harness(source, tmp_path, monkeypatch)
    assert line is None, f"the harness ran a function deploy refuses: {result!r}"
    if name == "async":
        assert isinstance(result, runner.AssetLoadError)
        assert str(result) == f"{_PATH}: an asset function must not be async"


@pytest.mark.parametrize("name", sorted(_ONLY_RUNNING_TELLS))
def test_a_rebound_name_deploys_and_the_harness_refuses_it_without_running_anything(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _ONLY_RUNNING_TELLS[name]
    assert _discovered(source) is not None
    line, result = _harness(source, tmp_path, monkeypatch)
    assert line is None
    assert isinstance(result, runner.AssetLoadError), result
    assert "replaced or wrapped" in str(result)


@pytest.mark.parametrize(
    "name",
    [
        "model",
        "_m",
        "M1",
        "m" * 128,
        "m" * 129,
        "modèle",
        "mo del",
        "1m",
        "",
        "m\n",
        "\uff4dodel",
        "m-1",
    ],
)
def test_deploy_and_harness_agree_on_the_name_of_a_parameter_that_reads_an_artifact(
    name: str,
) -> None:
    """Deploy refuses exactly the names with which the harness exits with status 2."""
    assert (ARTIFACT_PARAMETER.fullmatch(name) is None) == (
        runner._PARAMETER.fullmatch(name) is None
    )
    assert ARTIFACT_PARAMETER.pattern == runner._PARAMETER.pattern


@pytest.mark.parametrize(
    ("first", "second", "clash"),
    [
        ("Model", "model", True),
        ("MODEL", "model", True),
        ("model_a", "Model_A", True),
        ("model", "models", False),
        ("a", "b", False),
        ("model", "model_", False),
    ],
)
def test_deploy_and_harness_agree_that_two_artifact_parameters_may_not_differ_only_in_case(
    first: str, second: str, clash: bool
) -> None:
    """The harness refuses the document exactly when deploy reports the asset."""
    source = (
        "from lakana import asset\n\n\n"
        f'@asset(inputs={{"{first}": "models.a", "{second}": "models.b"}})\n'
        f"def scores({first}, {second}):\n    return 1\n"
    )
    parsed = _discovered(source)
    assert parsed is not None
    deploy_refuses = bool(_artifact_parameter_issues(parsed, {"models.a", "models.b"}))
    inputs = {first: "models.a", second: "models.b"}
    document: dict[str, object] = {
        "input_kinds": dict.fromkeys(inputs, "artifact"),
        "input_versions": dict.fromkeys(inputs, 1),
    }
    try:
        runner._input_fields(document, inputs)
    except ValueError as exc:
        assert "differ only in case" in str(exc)
        harness_refuses = True
    else:
        harness_refuses = False
    assert deploy_refuses is harness_refuses is clash


def test_the_sdk_routes_the_kinds_the_worker_routes() -> None:
    """The SDK gives the proxy to the kinds the worker sends through it; the relay's alias."""
    from lakana.ingest import connections as sdk_connections
    from lakana_core.connections.endpoints import PROXY_KINDS
    from lakana_worker.launcher.requests import RELAY_ALIAS

    assert {kind.value for kind in PROXY_KINDS} == sdk_connections._PROXY_KINDS
    assert sdk_connections._RELAY_HOST == RELAY_ALIAS


def test_the_health_signals_and_effects_are_the_same_in_core_and_the_sdk() -> None:
    from lakana_core.catalog.health_signals import COLUMN_SIGNALS, EFFECT_SIGNALS, EFFECTS

    assert sdk_assets._HEALTH_SIGNALS == EFFECT_SIGNALS
    assert sdk_assets._HEALTH_EFFECTS == EFFECTS
    assert frozenset(sdk_assets._COLUMN_SIGNALS) == COLUMN_SIGNALS


_DRIFT_CASES = (
    "health-drift",
    "drift-true",
    "drift-columns",
    "drift-all",
    "drift-unknown-key",
    "drift-no-columns",
    "drift-columns-text",
    "drift-columns-twice",
    "drift-bad-every",
    "drift-bad-threshold",
    "drift-bad-reference",
    "drift-by-three",
)


@pytest.mark.parametrize("name", _DRIFT_CASES)
def test_the_decorator_and_the_header_agree(name: str) -> None:
    """`drift=` gives the manifest's entry, or deploy's refusal, word for word."""
    from lakana_core.projects.drift import entry_drift

    source = _PLAIN.replace("@asset()", f"@asset({_ARGUMENT_CASES[name]})")
    refusal = _call(source)
    text = normalize_source(source)
    parsed = parse_python_asset(
        DiscoveredAsset(path=_PATH, table="gold.scores", text=text, kind="python"),
        AssetDefaults(),
    )
    if isinstance(parsed, ParsedAsset):
        assert refusal is None
        namespace: dict[str, object] = {"__name__": "parity"}
        exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
        spec = getattr(namespace["scores"], ASSET_ATTRIBUTE)
        assert parsed.metadata.drift is not None
        assert spec.drift == entry_drift(parsed.metadata.drift)
        return
    assert [issue.message for issue in parsed] == [refusal]


def test_the_drift_bounds_are_the_same_in_core_and_the_sdk() -> None:
    from lakana_core.drift.measures import THRESHOLD_RANGE
    from lakana_core.drift.profile import MAX_PROFILE_COLUMNS
    from lakana_core.projects import drift as core

    assert sdk_assets._DRIFT_KEYS == core.KEYS
    assert sdk_assets._DRIFT_MAX_COLUMNS == MAX_PROFILE_COLUMNS
    assert sdk_assets._DRIFT_MAX_BY == core.MAX_BY_COLUMNS
    assert sdk_assets._DRIFT_THRESHOLDS == THRESHOLD_RANGE
    assert sdk_assets._DRIFT_EVERY == core.EVERY_RANGE
    assert sdk_assets._DRIFT_UNITS == core._UNITS
    assert sdk_assets._DRIFT_DURATION.pattern == core._DURATION.pattern


def test_the_model_kinds_are_the_same_in_core_and_the_sdk() -> None:
    assert (
        sdk_assets.MODEL_KINDS == MODEL_KINDS == ("fact", "dimension", "wide", "staging", "feature")
    )


def test_the_measure_values_are_the_same_in_core_and_the_sdk() -> None:
    from lakana_core.projects import measures as core

    assert sdk_assets.AGGREGATIONS == core.AGGREGATIONS
    assert sdk_assets.ADDITIVITIES == core.ADDITIVITIES
    assert sdk_assets.UNITS == core.UNITS
    assert sdk_assets.CURRENT_CURRENCIES == core._CURRENT_CURRENCIES
    assert sdk_assets.WITHDRAWN_CURRENCIES == core._WITHDRAWN_CURRENCIES
    assert sdk_assets.CURRENCY_CODES == core.CURRENCY_CODES
    assert sdk_assets.MAX_MEASURES == core.MAX_MEASURES


@pytest.mark.parametrize(
    "measures",
    [
        {"m": "sum"},
        {"": {"aggregation": "sum", "unit": "count"}},
        {"m": {"unit": "count"}},
        {"m": {"aggregation": "total", "unit": "count"}},
        {"m": {"aggregation": "sum", "additivity": "full", "unit": "count"}},
        {"m": {"aggregation": "avg", "additivity": "additive", "currency": "EUR"}},
        {"m": {"aggregation": "count", "additivity": "non", "unit": "count"}},
        {"m": {"aggregation": "sum", "additivity": "semi", "unit": "count"}},
        {"m": {"aggregation": "sum", "not_over": "d", "unit": "count"}},
        {
            "m": {
                "aggregation": "sum",
                "additivity": "semi",
                "not_over": ["d", "d"],
                "unit": "count",
            }
        },
        {"m": {"aggregation": "sum"}},
        {"m": {"aggregation": "sum", "unit": "count", "currency": "EUR"}},
        {"m": {"aggregation": "sum", "unit": "kg"}},
        {"m": {"aggregation": "sum", "currency": "eur"}},
        {"m": {"aggregation": "sum", "unit": "count", "label": "a\nb"}},
        {"m": {"aggregation": "sum", "unit": "count", "label": "x" * 101}},
        {"m": {"aggregation": "sum", "unit": "count", "description": "x" * 4001}},
        {"m": {"aggregation": "sum", "unit": "count", "unitt": "x"}},
        {"s": {"aggregation": "sum", "additivity": "semi", "not_over": "s", "unit": "count"}},
        {f"c{i}": {"aggregation": "sum", "unit": "count"} for i in range(101)},
        {"x" * 1100: {"aggregation": "sum", "unit": "count"}},
        {"m": {"aggregation": 3, "unit": "count"}},
        {"m": {"aggregation": "sum", "additivity": "semi", "not_over": [""], "unit": "count"}},
        {
            "m": {
                "aggregation": "sum",
                "additivity": "semi",
                "not_over": ["a\u202eb"],
                "unit": "count",
            }
        },
        {"m": {"aggregation": "sum", "unit": "count", "label": " "}},
        {"m": {"aggregation": "sum", "unit": "count", "description": " "}},
        {"m": {"aggregation": "sum", "unit": "count", "label": "a\u202eb"}},
        {"m\u202e": {"aggregation": "sum", "unit": "count"}},
        {"a.b": {"aggregation": "sum", "unit": "count"}},
        {"a/b": {"aggregation": "sum", "unit": "count"}},
        {"m": {"aggregation": "sum", "additivity": "semi", "not_over": 3, "unit": "count"}},
        {"m": {"aggregation": "sum", "additivity": "semi", "not_over": [1], "unit": "count"}},
        {
            "m": {
                "aggregation": "sum",
                "additivity": "semi",
                "not_over": ["a", ["b"]],
                "unit": "count",
            }
        },
        {"m": {"aggregation": "sum", "additivity": "semi", "not_over": None, "unit": "count"}},
    ],
)
def test_a_bad_measure_gets_the_same_text_from_deploy_and_the_sdk(measures: object) -> None:
    """The field rules are worded once: the SDK raises the deploy issue's text."""
    import pydantic

    from lakana_core.projects.frontmatter import AssetMetadata
    from lakana_core.projects.project_config import pydantic_issues

    fields: dict[str, Any] = {"kind": "fact", "grain": "g", "key": "none"}
    with pytest.raises(pydantic.ValidationError) as deploy:
        AssetMetadata.model_validate({**fields, "measures": measures})
    (issue,) = pydantic_issues(deploy.value, path="a.py", line=1)
    with pytest.raises(ValueError) as sdk:
        cast("Any", sdk_assets.asset)(**fields, measures=measures)
    assert str(sdk.value) == issue.message


def test_a_null_not_over_means_no_columns_at_deploy_and_in_the_sdk() -> None:
    """`not_over: None` is left out, as every other measure field given as `None` is."""
    from lakana_core.projects.frontmatter import AssetMetadata

    measure: dict[str, Any] = {"aggregation": "sum", "unit": "count", "not_over": None}
    fields: dict[str, Any] = {"kind": "fact", "grain": "g", "key": "none"}
    deployed = AssetMetadata.model_validate({**fields, "measures": {"m": measure}})
    assert deployed.measures["m"].not_over == ()
    spec = cast("Any", sdk_assets.asset)(**fields, measures={"m": measure})(lambda: None)
    assert "not_over" not in getattr(spec, sdk_assets.ASSET_ATTRIBUTE).measures["m"]


@pytest.mark.parametrize(
    "texts",
    [
        {"label": "a\nb"},
        {"label": "x" * 101},
        {"label": " "},
        {"columns": {"c": {}}},
        {"columns": {"c": {"lable": "C"}}},
        {"columns": {"c": {"label": "a\nb"}}},
        {"label": "a\u202eb"},
        {"label": 3},
        {"columns": {"c": {"label": 3}}},
        {"columns": {"c": {"label": "a\u202eb"}}},
        {"columns": {"c": {"description": "a\u202eb"}}},
        {"columns": {"c": {"description": 3}}},
        {"columns": {"c": "a\u202eb"}},
        {"columns": {"c": 3}},
        {"columns": {"c": ["x"]}},
        {"columns": {"c": {"description": None}}},
        {"columns": {"c": {"label": None}}},
        {"columns": {"c\n": 3}},
        {"columns": {"c\n": {"lable": "C"}}},
        {"columns": {"c\u202e": "x"}},
        {"columns": {"c" * 200: {"lable": "C"}}},
        {"columns": {1: "x"}},
        {"columns": {1: 3}},
        {"columns": {"c": {"label": 3}, "d": "x"}},
        {"columns": {"é" * 100 + "\u202e": {"lable": "C"}}},
    ],
)
def test_a_bad_text_gets_the_same_words_from_deploy_and_the_sdk(texts: dict[str, Any]) -> None:
    """The label and long-form rules are worded once: the SDK raises the deploy issue's text."""
    import pydantic

    from lakana_core.projects.frontmatter import AssetMetadata
    from lakana_core.projects.project_config import pydantic_issues

    with pytest.raises(pydantic.ValidationError) as deploy:
        AssetMetadata.model_validate(texts)
    (issue,) = pydantic_issues(deploy.value, path="a.py", line=1)
    with pytest.raises(ValueError) as sdk:
        cast("Any", sdk_assets.asset)(**texts)
    assert str(sdk.value) == issue.message


def test_a_none_text_is_absent_at_deploy_and_in_the_sdk() -> None:
    """`label: None` beside a description is accepted by both, and neither keeps the `None`."""
    from lakana_core.projects.frontmatter import AssetMetadata

    columns: dict[str, Any] = {"c": {"label": None, "description": "x"}}
    deployed = AssetMetadata.model_validate({"columns": columns})
    assert (deployed.columns["c"].label, deployed.columns["c"].description) == (None, "x")
    spec = cast("Any", sdk_assets.asset)(columns=columns)(lambda: None)
    assert getattr(spec, sdk_assets.ASSET_ATTRIBUTE).columns == {"c": {"description": "x"}}


def test_the_sdk_words_the_type_rule_as_core_does() -> None:
    """The not-a-string text is copied into the SDK; the copy must be core's."""
    from lakana_core.projects.project_config import NOT_A_TEXT

    assert sdk_assets._NOT_A_TEXT == NOT_A_TEXT


def test_the_sdk_words_the_identifier_rule_as_core_does() -> None:
    """The column-name rule's text is copied into the SDK; the copy must be core's."""
    from lakana_core.projects.project_config import IDENTIFIER_MESSAGE

    assert sdk_assets._IDENTIFIER_MESSAGE == IDENTIFIER_MESSAGE


def test_the_sdk_words_the_free_text_rule_as_core_does() -> None:
    """The character rule's text is copied into the SDK; the copy must be core's, word for word."""
    from lakana_core.projects.project_config import FREE_TEXT_MESSAGE

    assert sdk_assets._FREE_TEXT_MESSAGE == FREE_TEXT_MESSAGE


def _deploy_messages(source: str) -> list[str]:
    """Run deploy discovery on a source and collect what it refuses.

    Parameters
    ----------
    source
        The asset file's text.

    Returns
    -------
    list of str
        The issues' texts; empty when discovery accepts the file.
    """
    parsed = parse_python_asset(
        DiscoveredAsset(
            path=_PATH, table="gold.scores", text=normalize_source(source), kind="python"
        ),
        AssetDefaults(),
    )
    return [] if isinstance(parsed, ParsedAsset) else [issue.message for issue in parsed]


@pytest.mark.parametrize(
    "arguments",
    [
        'write="history", key=["id"]',
        'write="history", kind="dimension", grain="g", key=["id"], watermark="ts"',
        'valid_from="changed_at"',
        "close_missing=True",
        'write="history", kind="dimension", grain="g", key=["id"], valid_from="id"',
        'write="history", kind="dimension", grain="g", key=["id"], evolve_schema=True',
    ],
)
def test_the_history_rules_read_the_same_in_core_and_the_sdk(arguments: str) -> None:
    source = _PLAIN.replace("@asset()", f"@asset({arguments})")
    refusal = _call(source)
    assert refusal is not None
    assert refusal in _deploy_messages(source)


@pytest.mark.parametrize(
    ("kind", "article"),
    [
        ("fact", "a fact"),
        ("dimension", "a dimension"),
        ("wide", "a wide table"),
        ("feature", "a feature table"),
    ],
)
def test_a_modelled_kind_without_grain_is_refused_by_both(kind: str, article: str) -> None:
    source = _PLAIN.replace("@asset()", f'@asset(kind="{kind}")')
    refusal = _call(source)
    assert refusal == f"{article} needs grain=: say in one sentence what one row is"
    assert any(f"is {article} and needs `grain:`" in m for m in _deploy_messages(source))


def test_a_history_asset_is_accepted_by_both() -> None:
    source = _PLAIN.replace(
        "@asset()",
        '@asset(write="history", kind="dimension", grain="g", key=["id"], '
        'valid_from="changed_at", close_missing=True)',
    )
    assert _call(source) is None
    parsed = _discovered(source)
    assert parsed is not None
    assert (parsed.metadata.valid_from, parsed.metadata.close_missing) == ("changed_at", True)
    assert sdk_assets.HISTORY_NEEDS_DIMENSION == HISTORY_NEEDS_DIMENSION


_FEATURE_RULES = {
    "feature-without-time": (
        sdk_assets._FEATURE_NEEDS_TIME,
        FEATURE_NEEDS_TIME.format(table="gold.scores"),
    ),
    "feature-key-none": (
        sdk_assets._FEATURE_KEY_NONE,
        FEATURE_KEY_NONE.format(table="gold.scores"),
    ),
    "feature-without-key": (
        sdk_assets._FEATURE_NEEDS_KEY,
        FEATURE_NEEDS_KEY.format(table="gold.scores"),
    ),
    "time-on-a-dimension": (sdk_assets._TIME_NEEDS_KIND, TIME_NEEDS_KIND),
    "time-without-kind": (sdk_assets._TIME_NEEDS_KIND, TIME_NEEDS_KIND),
    "feature-time-with-history": (sdk_assets._TIME_WITH_HISTORY, TIME_WITH_HISTORY),
    "feature-time-in-key": (
        sdk_assets._TIME_IN_KEY.format(time="day"),
        TIME_IN_KEY.format(time="day"),
    ),
    "feature-time-in-key-other-case": (
        sdk_assets._TIME_IN_KEY.format(time="day"),
        TIME_IN_KEY.format(time="day"),
    ),
    "feature-time-with-merge": (
        sdk_assets._FEATURE_NO_MERGE.format(time="day"),
        FEATURE_NO_MERGE.format(time="day"),
    ),
}
"""Each feature or `time` rule: the SDK's text (its `=` spelling) and core's (the header's)."""


@pytest.mark.parametrize("name", sorted(_FEATURE_RULES))
def test_the_feature_and_time_rules_refuse_with_the_same_rule_in_core_and_the_sdk(
    name: str,
) -> None:
    """Both sides refuse each case first with the same rule, each in its own spelling."""
    source = _PLAIN.replace("@asset()", f"@asset({_ARGUMENT_CASES[name]})")
    sdk_text, core_text = _FEATURE_RULES[name]
    assert _call(source) == sdk_text
    assert _deploy_messages(source) == [core_text]


@pytest.mark.parametrize(
    "name",
    ["feature-with-time", "feature-with-history", "feature-with-time-and-append", "fact-with-time"],
)
def test_a_feature_or_a_fact_with_its_time_is_accepted_by_both(name: str) -> None:
    source = _PLAIN.replace("@asset()", f"@asset({_ARGUMENT_CASES[name]})")
    assert _call(source) is None
    parsed = _discovered(source)
    assert parsed is not None
    assert parsed.metadata.kind in ("feature", "fact")
    namespace: dict[str, object] = {"__name__": "parity"}
    exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
    assert getattr(namespace["scores"], ASSET_ATTRIBUTE).time == parsed.metadata.time


def test_a_history_feature_table_is_accepted_by_both() -> None:
    source = _PLAIN.replace("@asset()", f"@asset({_ARGUMENT_CASES['feature-with-history']})")
    assert _call(source) is None
    parsed = _discovered(source)
    assert parsed is not None
    assert (parsed.metadata.kind, parsed.metadata.write, parsed.metadata.time) == (
        "feature",
        "history",
        None,
    )
    assert sdk_assets.HISTORY_NEEDS_DIMENSION == HISTORY_NEEDS_DIMENSION


def test_the_kinds_that_take_a_time_or_history_are_the_same_in_core_and_the_sdk() -> None:
    assert sdk_assets._TIME_KINDS == TIME_KINDS == ("fact", "feature")
    assert sdk_assets._HISTORY_KINDS == HISTORY_KINDS == ("dimension", "feature")


def test_the_training_set_limits_are_the_same_in_core_and_the_sdk() -> None:
    assert sdk_assets.MAX_FEATURE_NAMES == MAX_FEATURE_NAMES == 100
    assert sdk_assets.MAX_FEATURE_TABLES == MAX_FEATURE_TABLES == 16


def test_a_training_set_is_read_alike_by_deploy_and_the_decorator() -> None:
    source = _ACCEPTED["training-set"]
    parsed = _discovered(source)
    assert parsed is not None
    namespace: dict[str, object] = {"__name__": "parity"}
    exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
    declared = getattr(namespace["scores"], ASSET_ATTRIBUTE).inputs["train"]
    assert parsed.training_sets == (
        ("train", TrainingSetDecl(declared.spine, declared.features, declared.time)),
    )
    assert parsed.inputs == (("other", "gold.o"),)


_MOST = ", ".join(f'"gold.f{i}"' for i in range(MAX_FEATURE_NAMES))
_TRAINING_SET_REFUSALS = {
    "spine-one-part": 'spine="churn_spine", features=["gold.f"]',
    "spine-empty-part": 'spine="gold.", features=["gold.f"]',
    "spine-blank-part": 'spine="gold. ", features=["gold.f"]',
    "spine-slash": 'spine="gold/x.s", features=["gold.f"]',
    "spine-format-character": 'spine="gold.s\\u200b", features=["gold.f"]',
    "spine-number": 'spine=3, features=["gold.f"]',
    "spine-none": 'spine=None, features=["gold.f"]',
    "features-string": 'spine="gold.s", features="gold.f"',
    "features-empty": 'spine="gold.s", features=[]',
    "features-none": 'spine="gold.s", features=None',
    "features-set": 'spine="gold.s", features={"gold.f"}',
    "features-one-part": 'spine="gold.s", features=["f"]',
    "features-number": 'spine="gold.s", features=["gold.f", 3]',
    "features-empty-part": 'spine="gold.s", features=["gold..f"]',
    "features-nul": 'spine="gold.s", features=["gold.f\\x00"]',
    "features-twice": 'spine="gold.s", features=["gold.f", "gold.f"]',
    "features-too-many": f'spine="gold.s", features=[{_MOST}, "gold.extra"]',
    "time-number": 'spine="gold.s", features=["gold.f"], time=3',
    "time-empty": 'spine="gold.s", features=["gold.f"], time=""',
    "time-format-character": 'spine="gold.s", features=["gold.f"], time="as\\u200bof"',
}
"""Every refusal of `training_set`, as its arguments; deploy refuses each with the SDK's text."""


@pytest.mark.parametrize("name", sorted(_TRAINING_SET_REFUSALS))
def test_deploy_refuses_a_training_set_with_the_sdk_s_words(name: str) -> None:
    source = _TRAINING_SET.replace("ARGS", _TRAINING_SET_REFUSALS[name])
    refusal = _call(source)
    assert refusal is not None
    assert _deploy_messages(source) == [f"Training set `train`: {refusal}"]


def test_both_name_the_next_step_for_a_feature_listed_twice() -> None:
    source = _TRAINING_SET.replace("ARGS", _TRAINING_SET_REFUSALS["features-twice"])
    assert _call(source) == "features= lists `gold.f` twice; list it once"


def test_the_most_names_are_accepted_by_both() -> None:
    source = _TRAINING_SET.replace("ARGS", f'spine="gold.s", features=[{_MOST}]')
    assert _call(source) is None
    parsed = _discovered(source)
    assert parsed is not None
    assert len(parsed.training_sets[0][1].features) == MAX_FEATURE_NAMES


def test_the_batch_limits_are_the_same_in_core_and_the_sdk() -> None:
    assert (sdk_assets.MIN_BATCH_ROWS, sdk_assets.MAX_BATCH_ROWS) == (
        MIN_BATCH_ROWS,
        MAX_BATCH_ROWS,
    )
    assert sdk_assets.DEFAULT_BATCH_ROWS == DEFAULT_BATCH_ROWS == 100_000
    assert sdk_assets.Batched.__dataclass_fields__["rows"].default == DEFAULT_BATCH_ROWS


_BATCHED = """\
import lakana


@lakana.asset(inputs={"rows": lakana.batched(ARGS), "other": "gold.o"}, output="artifact")
def scores(rows, other):
    return None
"""


@pytest.mark.parametrize(
    ("args", "decl"),
    [
        ('"gold.c"', BatchedDecl("rows", DEFAULT_BATCH_ROWS)),
        ('"gold.c", rows=1000', BatchedDecl("rows", 1000)),
        ('lakana.training_set(spine="gold.s", features=["gold.f"]), rows=1000000', None),
    ],
)
def test_a_batched_input_is_read_alike_by_deploy_and_the_decorator(
    args: str, decl: BatchedDecl | None
) -> None:
    source = _BATCHED.replace("ARGS", args)
    parsed = _discovered(source)
    assert parsed is not None
    namespace: dict[str, object] = {"__name__": "parity"}
    exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
    declared = getattr(namespace["scores"], ASSET_ATTRIBUTE).inputs["rows"]
    assert parsed.batched == BatchedDecl("rows", declared.rows)
    if decl is not None:
        assert parsed.batched == decl
        assert parsed.inputs == (("rows", declared.source), ("other", "gold.o"))
    else:
        assert parsed.training_sets == (
            ("rows", TrainingSetDecl(declared.source.spine, declared.source.features, None)),
        )


_BATCHED_REFUSALS = {
    "source-one-part": '"customers"',
    "source-empty-part": '"gold."',
    "source-slash": '"gold/x.c"',
    "source-format-character": '"gold.c\\u200b"',
    "source-number": "3",
    "source-none": "None",
    "source-list": '["gold.c"]',
    "rows-too-few": '"gold.c", rows=999',
    "rows-too-many": '"gold.c", rows=1000001',
    "rows-negative": '"gold.c", rows=-1',
    "rows-text": '"gold.c", rows="5000"',
    "rows-float": '"gold.c", rows=5000.0',
    "rows-bool": '"gold.c", rows=True',
    "rows-none": '"gold.c", rows=None',
    "rows-huge": '"gold.c", rows=' + "9" * 30,
}
"""Every refusal of `batched`, as its arguments; deploy refuses each with the SDK's text."""


@pytest.mark.parametrize("name", sorted(_BATCHED_REFUSALS))
def test_deploy_refuses_a_batched_input_with_the_sdk_s_words(name: str) -> None:
    source = _BATCHED.replace("ARGS", _BATCHED_REFUSALS[name])
    refusal = _call(source)
    assert refusal is not None
    assert _deploy_messages(source) == [f"input 'rows': {refusal}"]


def test_deploy_refuses_two_batched_inputs_with_the_sdk_s_words() -> None:
    source = _BATCHED.replace('"other": "gold.o"', '"other": lakana.batched("gold.o")').replace(
        "ARGS", '"gold.c"'
    )
    refusal = _call(source)
    assert refusal is not None
    assert _deploy_messages(source) == [refusal]


_GENERATORS = {
    "yields": ("    yield rows\n", True),
    "yields-from": ("    yield from [rows]\n", True),
    "yields-in-a-loop": ("    for frame in rows:\n        yield frame\n", True),
    "yields-after-return": ("    return rows\n    yield rows\n", True),
    "yields-in-a-default": (
        "    def inner(a=(yield rows)):\n        pass\n    return inner\n",
        True,
    ),
    "yields-in-a-decorator": (
        "    @(yield rows)\n    def inner():\n        pass\n",
        True,
    ),
    "yields-in-a-class-keyword": (
        "    class K(metaclass=(yield rows)):\n        pass\n",
        True,
    ),
    "yields-in-a-lambda-default": ("    f = lambda a=(yield rows): a\n", True),
    "returns": ("    return rows\n", False),
    "nested-function": ("    def inner():\n        yield rows\n    return inner\n", False),
    "nested-lambda": ("    f = lambda: (yield rows)\n    return f\n", False),
    "nested-class": (
        "    class K:\n        def m(self):\n            yield rows\n    return K\n",
        False,
    ),
    "generator-expression": ("    return list(x for x in rows)\n", False),
}
"""Function bodies, and whether the function is a generator."""


@pytest.mark.parametrize("name", sorted(_GENERATORS))
def test_deploy_and_the_harness_agree_on_what_yields(name: str) -> None:
    body, expected = _GENERATORS[name]
    source = "import lakana\n\n\n@lakana.asset(inputs={'rows': 'gold.c'})\ndef scores(rows):\n"
    source += body
    parsed = _discovered(source)
    assert parsed is not None
    namespace: dict[str, object] = {"__name__": "parity"}
    exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
    function = namespace["scores"]
    assert inspect.isgeneratorfunction(function) is parsed.yields is expected


_GENERATOR_REFUSALS = {
    "merge": 'write="merge", key=["id"]',
    "history": 'write="history", key=["id"], kind="dimension", grain="g"',
    "artifact": 'output="artifact"',
    "connections": 'connections=["files"]',
}


@pytest.mark.parametrize("name", sorted(_GENERATOR_REFUSALS))
def test_deploy_refuses_a_generator_with_the_sdk_s_words(name: str) -> None:
    source = (
        "import lakana\n\n\n"
        f"@lakana.asset(inputs={{'rows': 'gold.c'}}, {_GENERATOR_REFUSALS[name]})\n"
        "def scores(rows):\n    yield rows\n"
    )
    refusal = _call(source)
    assert refusal is not None
    assert _deploy_messages(source) == [refusal]


def test_the_formats_are_the_same_in_core_and_the_sdk() -> None:
    """The SDK keeps its own copy of the formats and limits of a model version's record."""
    assert sdk_formats.MODEL_FORMATS == core_formats.MODEL_FORMATS
    assert sdk_formats.RUNS_CODE_FORMATS == core_formats.RUNS_CODE_FORMATS
    assert sdk_formats.XGBOOST_CLASSES == core_formats.XGBOOST_CLASSES
    for name in ("MAX_PARAMS", "MAX_METRICS", "MAX_FEATURES", "MAX_PARAM_TEXT", "NAME_PATTERN"):
        assert getattr(sdk_formats, name) == getattr(core_formats, name), name
    assert set(sdk_formats.FILES) == set(core_formats.MODEL_FORMATS)
    assert sdk_ml.FORMAT_UNKNOWN + "." == core_record.FORMAT_UNKNOWN
    assert sdk_ml.NAME_REFUSED + "." == core_record.NAME_REFUSED
    assert sdk_ml.METRIC_NOT_FINITE + "." == core_record.METRIC_NOT_FINITE
    assert sdk_ml.PARAM_VALUE + "." == core_record.PARAM_VALUE
    assert sdk_ml.TOO_MANY + "." == core_record.TOO_MANY


_SCORING = """\
import lakana


@lakana.asset(inputs={"model": MODEL, "rows": ROWS})
def scores(model, rows):
    return None
"""
"""A scoring asset; MODEL and ROWS stand for its two inputs' literals."""


def _scoring(model: str = '"gold.churn_model"', rows: str = '"gold.c"') -> str:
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
    return _SCORING.replace("MODEL", model).replace("ROWS", rows)


@pytest.mark.parametrize(
    "rows",
    [
        'lakana.scoring_set(spine="gold.c", model="model")',
        'lakana.scoring_set(spine="gold.c", model="model", time="as_of")',
        'lakana.scoring_set(spine="gold.c", model="model", drift=False)',
        'lakana.batched(lakana.scoring_set(spine="gold.c", model="model"), rows=2000)',
    ],
)
def test_a_scoring_set_is_read_alike_by_deploy_and_the_decorator(rows: str) -> None:
    source = _scoring('"gold.churn_model@7"', rows)
    parsed = _discovered(source)
    assert parsed is not None
    namespace: dict[str, object] = {"__name__": "parity"}
    exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
    spec = getattr(namespace["scores"], ASSET_ATTRIBUTE)
    declared = spec.inputs["rows"]
    if isinstance(declared, sdk_assets.Batched):
        assert parsed.batched == BatchedDecl("rows", declared.rows)
        declared = declared.source
    assert parsed.scoring_sets == (
        ("rows", ScoringSetDecl(declared.spine, declared.model, declared.time, declared.drift)),
    )
    chosen = sdk_assets.selected(cast("str", spec.inputs["model"]))
    assert chosen.version is not None
    assert parsed.inputs == (("model", chosen.name),)
    assert parsed.model_selectors == (ModelSelector("model", version=chosen.version),)


_SCORING_REFUSALS = {
    "spine-one-part": ('"gold.m"', 'lakana.scoring_set(spine="c", model="model")', True),
    "spine-number": ('"gold.m"', 'lakana.scoring_set(spine=3, model="model")', True),
    "model-not-a-name": ('"gold.m"', 'lakana.scoring_set(spine="gold.c", model="a b")', True),
    "model-number": ('"gold.m"', 'lakana.scoring_set(spine="gold.c", model=3)', True),
    "time-number": ('"gold.m"', 'lakana.scoring_set(spine="gold.c", model="model", time=3)', True),
    "time-empty": ('"gold.m"', 'lakana.scoring_set(spine="gold.c", model="model", time="")', True),
    "time-format": (
        '"gold.m"',
        'lakana.scoring_set(spine="gold.c", model="model", time="a\\u200bb")',
        True,
    ),
    "model-not-an-input": ('"gold.m"', 'lakana.scoring_set(spine="gold.c", model="x")', False),
    "drift-not-a-bool": (
        '"gold.m"',
        'lakana.scoring_set(spine="gold.c", model="model", drift="off")',
        True,
    ),
    "pin-word": ('"gold.m@Champion"', '"gold.c"', False),
    "pin-reserved": ('"gold.m@latest"', '"gold.c"', False),
    "pin-zero": ('"gold.m@0"', '"gold.c"', False),
    "pin-large": ('"gold.m@2147483648"', '"gold.c"', False),
    "pin-one-part": ('"m@7"', '"gold.c"', False),
    "batched-pin": ('"gold.m"', 'lakana.batched("gold.c@7")', True),
}
"""Each refusal of a scoring set or a pin, and whether deploy names the input first."""


@pytest.mark.parametrize("name", sorted(_SCORING_REFUSALS))
def test_deploy_refuses_a_scoring_set_or_a_pin_with_the_sdk_s_words(name: str) -> None:
    model, rows, prefixed = _SCORING_REFUSALS[name]
    source = _scoring(model, rows)
    refusal = _call(source)
    assert refusal is not None
    assert _deploy_messages(source) == [f"input 'rows': {refusal}" if prefixed else refusal]


_SHADOWING = """\
import lakana


@lakana.asset(inputs={"model": MODEL, "rows": "gold.c"}, predictions=PREDICTIONS)
def scores(model, rows):
    return None
"""
"""A scoring asset; MODEL and PREDICTIONS stand for the literals of its model and predictions."""


def _shadows(count: int) -> str:
    """Write a model input that acts on `a` and shadows `count` pointers.

    Parameters
    ----------
    count
        How many pointers it shadows.

    Returns
    -------
    str
        The literal.
    """
    names = ", ".join(f'"s{n}"' for n in range(count))
    return f'lakana.model_input("gold.m", act="a", shadow=[{names}])'


def _shadowing(model: str, predictions: str = "lakana.prediction_columns()") -> str:
    """Write a scoring asset that asks for Lakana's columns.

    Parameters
    ----------
    model
        The model input's literal.
    predictions
        The literal of `predictions=`.

    Returns
    -------
    str
        The file.
    """
    return _SHADOWING.replace("MODEL", model).replace("PREDICTIONS", predictions)


@pytest.mark.parametrize(
    ("model", "predictions"),
    [
        ('"gold.m@champion"', "lakana.prediction_columns()"),
        ('lakana.model_input("gold.m", act="champion")', "None"),
        ('lakana.model_input("gold.m", version=4)', "None"),
        ('lakana.model_input("gold.m")', "None"),
        (
            'lakana.model_input("gold.m", act="champion", shadow=["challenger", "next"])',
            "lakana.prediction_columns()",
        ),
        (
            'lakana.model_input("gold.m", act="champion", shadow=["c"])',
            'lakana.prediction_columns(version="v", pointer="p", act="a", scored_at=None, '
            'model="model")',
        ),
        (
            'lakana.model_input("gold.m", act="a", shadow=['
            + ", ".join(f'"s{n}"' for n in range(15))
            + "])",
            "lakana.prediction_columns()",
        ),
        (
            'lakana.model_input("gold.m", act="champion", split=["customer_id", "day"])',
            'lakana.prediction_columns(test="t", group="g")',
        ),
        (
            'lakana.model_input("gold.m", act="champion", shadow=["c"], split=["customer_id"])',
            "lakana.prediction_columns()",
        ),
        ('"gold.m@champion"', 'lakana.prediction_columns(group="arm")'),
    ],
)
def test_model_input_and_prediction_columns_are_read_alike(model: str, predictions: str) -> None:
    source = _shadowing(model, predictions)
    assert _call(source) is None
    parsed = _discovered(source)
    assert parsed is not None
    namespace: dict[str, object] = {"__name__": "parity"}
    exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
    spec = getattr(namespace["scores"], ASSET_ATTRIBUTE)
    declared = spec.inputs["model"]
    chosen = sdk_assets.selected(declared) if isinstance(declared, str) else declared
    assert parsed.inputs == (("model", chosen.name), ("rows", "gold.c"))
    expected = ModelSelector(
        "model",
        act=chosen.act,
        version=chosen.version,
        shadow=chosen.shadow,
        split=chosen.split,
    )
    assert parsed.model_selectors == (expected,)
    columns = spec.predictions
    assert parsed.predictions == (
        None
        if columns is None
        else PredictionsDecl(
            version=columns.version,
            pointer=columns.pointer,
            act=columns.act,
            scored_at=columns.scored_at,
            test=columns.test,
            group=columns.group,
            model=columns.model,
        )
    )


_SELECTOR_REFUSALS = {
    "act-reserved": ('lakana.model_input("gold.m", act="current")', "None", True),
    "act-upper": ('lakana.model_input("gold.m", act="Champion")', "None", True),
    "act-number": ('lakana.model_input("gold.m", act=3)', "None", True),
    "act-and-version": ('lakana.model_input("gold.m", act="a", version=2)', "None", True),
    "name-at": ('lakana.model_input("gold.m@2")', "None", True),
    "name-one-part": ('lakana.model_input("m")', "None", True),
    "version-zero": ('lakana.model_input("gold.m", version=0)', "None", True),
    "version-bool": ('lakana.model_input("gold.m", version=True)', "None", True),
    "version-huge": ('lakana.model_input("gold.m", version=1180591620717411303424)', "None", True),
    "shadow-string": ('lakana.model_input("gold.m", act="a", shadow="b")', "None", True),
    "shadow-no-act": ('lakana.model_input("gold.m", shadow=["b"])', "None", True),
    "shadow-twice": ('lakana.model_input("gold.m", act="a", shadow=["b", "b"])', "None", True),
    "shadow-act": ('lakana.model_input("gold.m", act="a", shadow=["a"])', "None", True),
    "shadow-reserved": ('lakana.model_input("gold.m", act="a", shadow=["latest"])', "None", True),
    "too-many": (
        'lakana.model_input("gold.m", act="a", shadow=['
        + ", ".join(f'"s{n}"' for n in range(16))
        + "])",
        "lakana.prediction_columns()",
        True,
    ),
    "columns-none": (
        '"gold.m@a"',
        "lakana.prediction_columns(version=None, pointer=None, act=None, scored_at=None)",
        False,
    ),
    "columns-same": ('"gold.m@a"', 'lakana.prediction_columns(version="act")', False),
    "columns-number": ('"gold.m@a"', "lakana.prediction_columns(pointer=3)", False),
    "columns-empty": ('"gold.m@a"', 'lakana.prediction_columns(act="")', False),
    "columns-unsafe": ('"gold.m@a"', 'lakana.prediction_columns(act="a\\u200bb")', False),
    "columns-model": ('"gold.m@a"', 'lakana.prediction_columns(model="a b")', False),
    "predictions-shape": ('"gold.m@a"', '"columns"', False),
    "predictions-not-an-input": ('"gold.m@a"', 'lakana.prediction_columns(model="x")', False),
    "shadow-without-columns": (
        'lakana.model_input("gold.m", act="a", shadow=["b"])',
        "None",
        False,
    ),
    "shadow-without-pointer": (
        'lakana.model_input("gold.m", act="a", shadow=["b"])',
        "lakana.prediction_columns(pointer=None)",
        False,
    ),
    "shadow-not-predicted": (
        'lakana.model_input("gold.m", act="a", shadow=["b"])',
        'lakana.prediction_columns(model="rows")',
        False,
    ),
    "split-no-act": ('lakana.model_input("gold.m", split=["k"])', "None", True),
    "split-string": ('lakana.model_input("gold.m", act="a", split="k")', "None", True),
    "split-empty-name": ('lakana.model_input("gold.m", act="a", split=[""])', "None", True),
    "split-number": ('lakana.model_input("gold.m", act="a", split=[3])', "None", True),
    "split-unsafe": ('lakana.model_input("gold.m", act="a", split=["a\\u200bb"])', "None", True),
    "split-twice": ('lakana.model_input("gold.m", act="a", split=["k", "k"])', "None", True),
    "split-too-many": (
        'lakana.model_input("gold.m", act="a", split=["a", "b", "c", "d", "e"])',
        "None",
        True,
    ),
    "split-without-columns": ('lakana.model_input("gold.m", act="a", split=["k"])', "None", False),
    "split-without-scored-at": (
        'lakana.model_input("gold.m", act="a", split=["k"])',
        "lakana.prediction_columns(scored_at=None)",
        False,
    ),
    "split-not-predicted": (
        'lakana.model_input("gold.m", act="a", split=["k"])',
        'lakana.prediction_columns(model="rows")',
        False,
    ),
    "split-lakanas": (
        'lakana.model_input("gold.m", act="a", split=["AB_TEST"])',
        "lakana.prediction_columns()",
        False,
    ),
    "columns-test-same": ('"gold.m@a"', 'lakana.prediction_columns(test="act")', False),
    "columns-group-empty": ('"gold.m@a"', 'lakana.prediction_columns(group="")', False),
}
"""Each refusal of a model input or of `predictions=`, and whether deploy names the input first."""


@pytest.mark.parametrize("name", sorted(_SELECTOR_REFUSALS))
def test_deploy_refuses_a_model_input_or_predictions_with_the_sdk_s_words(name: str) -> None:
    model, predictions, prefixed = _SELECTOR_REFUSALS[name]
    source = _shadowing(model, predictions)
    refusal = _call(source)
    assert refusal is not None
    assert _deploy_messages(source) == [f"input 'model': {refusal}" if prefixed else refusal]


def test_the_model_input_rules_are_the_same_in_core_and_the_sdk() -> None:
    assert sdk_assets.MAX_SHADOWS == model_selectors.MAX_SHADOWS == 15
    assert sdk_assets.POINTER_PATTERN.pattern == POINTER_PATTERN.pattern
    assert sdk_assets.RESERVED_POINTERS == RESERVED_POINTERS
    defaults = sdk_assets.prediction_columns()
    assert {
        "version": defaults.version,
        "pointer": defaults.pointer,
        "act": defaults.act,
        "scored_at": defaults.scored_at,
    } == model_selectors.DEFAULT_PREDICTION_COLUMNS
    assert PredictionsDecl().names() == defaults.names()
    assert PredictionsDecl().names(split=True) == defaults.names(split=True)
    assert sdk_assets.MAX_SPLIT_COLUMNS == model_selectors.MAX_SPLIT_COLUMNS == 4
    assert (sdk_assets.DEFAULT_TEST_COLUMN, sdk_assets.DEFAULT_GROUP_COLUMN) == (
        asset_model.DEFAULT_TEST_COLUMN,
        asset_model.DEFAULT_GROUP_COLUMN,
    )


_OUTCOME = """\
import lakana


@lakana.asset(inputs={"rows": ROWS})
def scores(rows):
    return None
"""
"""An evaluation asset; ROWS stands for its one input's literal."""


@pytest.mark.parametrize(
    "rows",
    [
        'lakana.outcome_set(spine="gold.s", outcome="gold.o", within="30d")',
        'lakana.outcome_set(spine="gold.s", outcome="gold.o", at="target", columns=["units"], '
        'name="actual", settle="0d", key=["store_id"])',
        'lakana.outcome_set(spine="gold.s", outcome="gold.o", within="12h", time="as_of", '
        'columns=("churned",))',
        'lakana.batched(lakana.outcome_set(spine="gold.s", outcome="gold.o", within="1d"), '
        "rows=2000)",
    ],
)
def test_an_outcome_set_is_read_alike_by_deploy_and_the_decorator(rows: str) -> None:
    source = _OUTCOME.replace("ROWS", rows)
    parsed = _discovered(source)
    assert parsed is not None
    namespace: dict[str, object] = {"__name__": "parity"}
    exec(compile(source, _PATH, "exec"), namespace)  # nosec B102 -- the test's own literal
    declared = getattr(namespace["scores"], ASSET_ATTRIBUTE).inputs["rows"]
    if isinstance(declared, sdk_assets.Batched):
        assert parsed.batched == BatchedDecl("rows", declared.rows)
        declared = declared.source
    assert parsed.outcome_sets == (("rows", OutcomeSetDecl(**vars(declared))),)
    assert parsed.references == ("gold.o", "gold.s")


def test_an_outcome_set_through_its_imported_name_is_read_alike() -> None:
    source = _OUTCOME.replace("import lakana\n", "import lakana\nfrom lakana import outcome_set\n")
    source = source.replace("ROWS", 'outcome_set(spine="gold.s", outcome="gold.o", within="1d")')
    parsed = _discovered(source)
    assert parsed is not None
    assert parsed.outcome_sets == (
        ("rows", OutcomeSetDecl(spine="gold.s", outcome="gold.o", within="1d")),
    )


_OUTCOME_REFUSALS = {
    "spine": 'spine="s", outcome="gold.o", within="1d"',
    "outcome": 'spine="gold.s", outcome=3, within="1d"',
    "neither": 'spine="gold.s", outcome="gold.o"',
    "both": 'spine="gold.s", outcome="gold.o", within="1d", at="t"',
    "within-zero": 'spine="gold.s", outcome="gold.o", within="0d"',
    "within-unit": 'spine="gold.s", outcome="gold.o", within="1w"',
    "at-empty": 'spine="gold.s", outcome="gold.o", at=""',
    "at-format": 'spine="gold.s", outcome="gold.o", at="a\\u200bb"',
    "time-with-at": 'spine="gold.s", outcome="gold.o", at="t", time="as_of"',
    "settle": 'spine="gold.s", outcome="gold.o", within="1d", settle="-1d"',
    "columns-string": 'spine="gold.s", outcome="gold.o", within="1d", columns="x"',
    "columns-twice": 'spine="gold.s", outcome="gold.o", within="1d", columns=["x", "X"]',
    "columns-format": 'spine="gold.s", outcome="gold.o", within="1d", columns=["a\\nb"]',
    "name": 'spine="gold.s", outcome="gold.o", within="1d", name="1st"',
    "key-empty": 'spine="gold.s", outcome="gold.o", within="1d", key=[]',
    "time-empty": 'spine="gold.s", outcome="gold.o", within="1d", time=""',
    "clash": 'spine="gold.s", outcome="gold.o", within="1d", columns=["at"]',
}
"""Every kind of refusal of `outcome_set`, as its arguments."""


@pytest.mark.parametrize("name", sorted(_OUTCOME_REFUSALS))
def test_deploy_refuses_an_outcome_set_with_the_sdk_s_words(name: str) -> None:
    source = _OUTCOME.replace("ROWS", f"lakana.outcome_set({_OUTCOME_REFUSALS[name]})")
    refusal = _call(source)
    assert refusal is not None
    assert _deploy_messages(source) == [f"input 'rows': {refusal}"]


def test_the_outcome_set_codes_tell_a_clash_from_the_rest() -> None:
    def codes(arguments: str) -> list[str | None]:
        parsed = parse_python_asset(
            DiscoveredAsset(
                path=_PATH,
                table="gold.scores",
                text=_OUTCOME.replace("ROWS", f"lakana.outcome_set({arguments})"),
                kind="python",
            ),
            AssetDefaults(),
        )
        assert not isinstance(parsed, ParsedAsset)
        return [issue.code for issue in parsed]

    assert codes(_OUTCOME_REFUSALS["clash"]) == ["outcome_column_clash"]
    assert codes(_OUTCOME_REFUSALS["both"]) == ["outcome_set_invalid"]
    assert codes('spine="gold.s", outcome="gold.o", within=x') == ["outcome_set_invalid"]


def test_an_outcome_set_deploy_cannot_read_is_refused_with_its_form() -> None:
    source = _OUTCOME.replace("ROWS", 'lakana.outcome_set("gold.s", outcome="gold.o")')
    assert _deploy_messages(source) == [
        "input 'rows': write an outcome set as `lakana.outcome_set(spine=..., outcome=..., "
        'within="30d")` with `import lakana`, or as `outcome_set(...)` with `from lakana import '
        "outcome_set`; aliases, variables and positional arguments are not resolved"
    ]


def test_the_outcome_set_rules_are_the_same_in_core_and_the_sdk() -> None:
    for name in (
        "MAX_OUTCOME_COLUMNS",
        "MAX_OUTCOME_KEY",
        "MAX_OUTCOME_SECONDS",
        "OUTCOME_UNITS",
        "OUTCOME_SPINE",
        "OUTCOME_TABLE",
        "OUTCOME_MODE",
        "OUTCOME_WITHIN",
        "OUTCOME_SETTLE",
        "OUTCOME_AT",
        "OUTCOME_TIME",
        "OUTCOME_TIME_WITH_AT",
        "OUTCOME_COLUMNS",
        "OUTCOME_KEY",
        "OUTCOME_TOO_MANY",
        "OUTCOME_TWICE",
        "OUTCOME_NAME_TEXT",
        "OUTCOME_CLASH",
    ):
        assert getattr(sdk_assets, name) == getattr(core_outcomes, name), name
    assert sdk_assets.OUTCOME_NAME.pattern == core_outcomes.OUTCOME_NAME.pattern
    assert sdk_assets.OUTCOME_DURATION.pattern == core_outcomes.OUTCOME_DURATION.pattern
    assert MAX_WITHIN.total_seconds() == core_outcomes.MAX_OUTCOME_SECONDS
