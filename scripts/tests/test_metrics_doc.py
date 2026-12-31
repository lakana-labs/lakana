"""The reference page of the metrics and the metrics in the code cannot drift.

The names, labels and label values are a promise from v1.0.0, so a change to the code is a change
to `docs/site/reference/metrics.md`, where a reviewer sees what it breaks.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr, ValidationError

from lakana_core.runs.metrics import QUERY_SECONDS, RUN_SECONDS
from lakana_server.openmetrics import FAMILIES
from lakana_server.settings import MetricsConfig

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "docs/site/reference/metrics.md"
HOW_TO = ROOT / "docs/site/how-to/watch-with-a-monitoring-system.md"
ALERTS = ROOT / "docs/examples/metrics-alerts.yml"


def test_the_page_lists_every_metric_with_its_label_and_values() -> None:
    rows = re.findall(r"^\| `(lakana_\w+)` \|(.*?)\| ", PAGE.read_text(), re.MULTILINE)
    documented = [(name, tuple(re.findall(r"`(\w+)`", labels))) for name, labels in rows]

    assert documented == [
        (family.name, (family.label, *family.values) if family.label else ()) for family in FAMILIES
    ]


def test_the_page_lists_the_classes_of_the_durations() -> None:
    text = " ".join(PAGE.read_text().split()).replace(" and ", ", ")

    for bounds in (QUERY_SECONDS, RUN_SECONDS):
        assert ", ".join(f"{bound:g}" for bound in bounds) in text


def test_a_name_ends_in_its_unit_and_never_like_a_counter() -> None:
    """The rules of the OpenMetrics format for names."""
    for family in FAMILIES:
        ending = family.name.rsplit("_", 1)[-1]
        assert (ending if ending in {"seconds", "ratio", "bytes"} else None) == family.unit
        assert ending not in {"total", "count", "sum", "bucket", "created", "info"}


def test_the_alerts_and_the_queries_of_the_how_to_ask_for_what_exists() -> None:
    """An alert on a name or value that does not exist never fires, and nothing says so."""
    rules = yaml.safe_load(ALERTS.read_text())["groups"][0]["rules"]
    queries = re.findall(r"^\|.*\| `(.*lakana_.*)` \|$", HOW_TO.read_text(), re.MULTILINE)
    assert len(rules) == 9 and len(queries) == 3
    known = {family.name: family for family in FAMILIES}

    for expression in [*(rule["expr"] for rule in rules), *queries]:
        for name, matchers in re.findall(r"(lakana_\w+)(?:\{(.*?)\})?", expression):
            family = known[name.removesuffix("_bucket")]
            for label, values in re.findall(r'(\w+)=~?"(.*?)"', matchers):
                assert label == family.label
                assert set(values.split("|")) <= set(family.values)


def test_the_token_of_the_example_is_refused_with_what_to_do() -> None:
    """A token that is printed in the docs must not open anybody's metrics."""
    name, _, value = (ROOT / "docs/examples/metrics.env").read_text().strip().partition("=")
    assert name == "LAKANA_METRICS__TOKEN" and value

    with pytest.raises(ValidationError, match="openssl rand -hex 32"):
        MetricsConfig(token=SecretStr(value.strip("'")))


def test_the_example_files_name_the_setting_that_exists() -> None:
    variable = "LAKANA_METRICS__TOKEN"
    assert MetricsConfig.model_fields["token"]
    service = yaml.safe_load((ROOT / "docs/examples/metrics-compose.yaml").read_text())
    assert service["services"]["server"]["environment"] == {variable: f"${{{variable}:-}}"}
