"""Tests for deprecated project-file keys and renamed settings."""

from __future__ import annotations

import logging
from datetime import date

import pytest

from lakana_core import deprecation
from lakana_core.deprecation import (
    DeprecatedKey,
    RenamedSetting,
    SettingConflictError,
    deprecated_key_warnings,
    deprecated_settings_in,
    log_renamed_settings,
    read_renamed_settings,
)
from lakana_core.projects.discovery import DiscoveredAsset
from lakana_core.projects.yaml_loader import exact_key_line

SINCE = date(2026, 12, 7)
RENAMED = (RenamedSetting("LAKANA_RUNNER", "LAKANA_RUN__RUNNER", SINCE),)
KEYS = (
    DeprecatedKey("lakana.yaml", "defaults.layer", SINCE, "defaults.tier"),
    DeprecatedKey("front matter", "owner", SINCE, "owners"),
)

CONFIG = "name: shop\ndefaults:\n  layer: silver\n"
SQL = "/* lakana\ndescription: Orders.\nowner: ana\n*/\nselect 1\n"


def test_the_registries_are_empty_until_something_is_deprecated() -> None:
    assert deprecation.DEPRECATED_KEYS == ()
    assert deprecation.RENAMED_SETTINGS == ()
    assert deprecated_key_warnings(CONFIG, [DiscoveredAsset("assets/a/b.sql", "a.b", SQL)]) == []
    assert deprecated_settings_in({"LAKANA_RUNNER": "docker"}) == ([], {})


def test_a_deprecated_key_names_the_file_the_line_and_the_replacement() -> None:
    assets = [
        DiscoveredAsset("assets/silver/z.sql", "silver.z", "\n" + SQL),
        DiscoveredAsset("assets/silver/a.sql", "silver.a", "select 1\n"),
        DiscoveredAsset("assets/silver/p.py", "silver.p", "owner = 1\n", kind="python"),
        DiscoveredAsset("assets/silver/o.sql", "silver.o", SQL.replace("owner", "owners")),
    ]

    assert deprecated_key_warnings(CONFIG, assets, KEYS) == [
        'lakana.yaml:3: "defaults.layer" is deprecated since 2026-12-07 and is removed in 1.0.0; '
        'use "defaults.tier". The deploy reads it until then.',
        'assets/silver/z.sql:4: "owner" is deprecated since 2026-12-07 and is removed in 1.0.0; '
        'use "owners". The deploy reads it until then.',
    ]


def test_a_project_without_lakana_yaml_or_the_key_has_no_warning() -> None:
    assert deprecated_key_warnings(None, [], KEYS) == []
    assert deprecated_key_warnings("defaults:\n  tier: gold\n", [], KEYS) == []
    unclosed = DiscoveredAsset("assets/a/b.sql", "a.b", "/* lakana\nowner: ana\n")
    assert deprecated_key_warnings(None, [unclosed], KEYS) == []


def test_exact_key_line_needs_every_key_of_the_path() -> None:
    assert exact_key_line(CONFIG, ["defaults", "layer"]) == 3
    assert exact_key_line(CONFIG, ["defaults", "tier"]) is None
    assert exact_key_line(CONFIG, ["name", "x"]) is None
    assert exact_key_line("a: [", ["a"]) is None


def test_a_renamed_setting_is_read_under_its_new_name() -> None:
    environ = {"LAKANA_RUNNER": "docker", "OTHER": "x"}

    warnings = read_renamed_settings(environ, RENAMED)

    assert environ == {"LAKANA_RUNNER": "docker", "LAKANA_RUN__RUNNER": "docker", "OTHER": "x"}
    assert warnings == [
        'The setting "LAKANA_RUNNER" is deprecated since 2026-12-07 and is removed in 1.0.0; use '
        '"LAKANA_RUN__RUNNER". Its value is read as LAKANA_RUN__RUNNER until then.'
    ]


def test_the_same_value_under_both_names_is_accepted() -> None:
    environ = {"LAKANA_RUNNER": "docker", "LAKANA_RUN__RUNNER": "docker"}

    assert len(read_renamed_settings(environ, RENAMED)) == 1
    assert read_renamed_settings({"LAKANA_RUN__RUNNER": "local"}, RENAMED) == []


def test_old_and_new_setting_both_set_refuses_start() -> None:
    environ = {"LAKANA_RUNNER": "docker", "LAKANA_RUN__RUNNER": "local"}

    with pytest.raises(SettingConflictError) as caught:
        read_renamed_settings(environ, RENAMED)

    assert str(caught.value) == (
        "LAKANA_RUNNER and LAKANA_RUN__RUNNER are both set, to different values. LAKANA_RUNNER "
        "is the old name of LAKANA_RUN__RUNNER: remove LAKANA_RUNNER and keep the value you want "
        "in LAKANA_RUN__RUNNER."
    )
    assert environ == {"LAKANA_RUNNER": "docker", "LAKANA_RUN__RUNNER": "local"}


def test_each_warning_is_logged_with_its_code(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("lakana_core.test_deprecation")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        log_renamed_settings(logger, ["one 100%", "two"])

    assert [(r.getMessage(), getattr(r, "event", None)) for r in caplog.records] == [
        ("one 100%", "setting_deprecated"),
        ("two", "setting_deprecated"),
    ]
