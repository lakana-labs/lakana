"""Tests for deprecated project-file keys and renamed settings."""

from __future__ import annotations

import logging
from datetime import date

import pytest

from lakana_core.deprecation import (
    DeprecatedKey,
    RenamedSetting,
    SettingConflictError,
    deprecated_key_warnings,
    log_renamed_settings,
    read_renamed_settings,
)
from lakana_core.projects.checks import DiscoveredCheck
from lakana_core.projects.discovery import Checkout, DiscoveredAsset
from lakana_core.projects.glossary import DiscoveredGlossaryFile
from lakana_core.projects.translations import DiscoveredTranslation
from lakana_core.projects.yaml_loader import matching_key_lines

SINCE = date(2026, 12, 7)
RENAMED = (RenamedSetting("LAKANA_OLD_RUN", "LAKANA_RUN__RUNNER", SINCE),)
KEYS = (
    DeprecatedKey("lakana.yaml", ("defaults", "layer"), SINCE, "defaults.tier"),
    DeprecatedKey("front matter", ("owner",), SINCE, "owners"),
)

CONFIG = "name: shop\ndefaults:\n  layer: silver\n"
SQL = "/* lakana\ndescription: Orders.\nowner: ana\n*/\nselect 1\n"


def _checkout(
    config: str | None = None,
    *assets: DiscoveredAsset,
    checks: tuple[DiscoveredCheck, ...] = (),
    translations: tuple[DiscoveredTranslation, ...] = (),
    glossary: tuple[DiscoveredGlossaryFile, ...] | None = None,
) -> Checkout:
    """Build what a deploy finds in a commit.

    Parameters
    ----------
    config
        The text of `lakana.yaml`.
    *assets
        The asset files.
    checks
        The check files.
    translations
        The translation files.
    glossary
        The glossary files.

    Returns
    -------
    Checkout
        The checkout.
    """
    return Checkout(
        config_text=config,
        assets=assets,
        checks=checks,
        translations=translations,
        glossary=glossary,
    )


def _warning(where: str, key: str, instead: str) -> str:
    """Word a deploy's warning for a deprecated key.

    Parameters
    ----------
    where
        ``path:line``.
    key
        The key as found.
    instead
        What to write instead.

    Returns
    -------
    str
        The warning.
    """
    return (
        f'{where}: "{key}" is deprecated since 2026-12-07 and is removed in 1.0.0; '
        f'use "{instead}". The deploy reads it until then.'
    )


def test_a_deprecated_key_names_the_file_the_line_and_the_replacement() -> None:
    checkout = _checkout(
        CONFIG,
        DiscoveredAsset("assets/silver/z.sql", "silver.z", "\n" + SQL),
        DiscoveredAsset("assets/silver/a.sql", "silver.a", "select 1\n"),
        DiscoveredAsset("assets/silver/p.py", "silver.p", "owner = 1\n", kind="python"),
        DiscoveredAsset("assets/silver/o.sql", "silver.o", SQL.replace("owner", "owners")),
    )

    assert deprecated_key_warnings(checkout, KEYS) == [
        _warning("lakana.yaml:3", "defaults.layer", "defaults.tier"),
        _warning("assets/silver/z.sql:4", "owner", "owners"),
    ]


def test_a_lakana_yaml_key_is_found_in_every_environment_override() -> None:
    config = (
        "name: shop\n"
        "environments:\n"
        "  prod:\n"
        "    defaults:\n"
        "      layer: gold\n"
        "  dev:\n"
        "    defaults:\n"
        "      tier: bronze\n"
        "defaults:\n"
        "  layer: silver\n"
    )

    assert deprecated_key_warnings(_checkout(config), KEYS) == [
        _warning(
            "lakana.yaml:5", "environments.prod.defaults.layer", "environments.prod.defaults.tier"
        ),
        _warning("lakana.yaml:10", "defaults.layer", "defaults.tier"),
    ]


def test_a_key_under_a_column_or_measure_of_a_header_is_found_by_a_wildcard() -> None:
    keys = (
        DeprecatedKey("front matter", ("columns", "*", "title"), SINCE, "columns.*.label"),
        DeprecatedKey("front matter", ("measures", "*", "format"), SINCE, "measures.*.unit"),
        DeprecatedKey("check header", ("severity",), SINCE, "on_failure"),
    )
    header = (
        "/* lakana\n"
        "columns:\n"
        "  order_id:\n"
        "    title: Order\n"
        "  amount:\n"
        "    label: Amount\n"
        "  net.amount:\n"
        "    title: Net\n"
        "measures:\n"
        "  revenue:\n"
        "    format: currency\n"
        "*/\n"
        "select 1\n"
    )
    checkout = _checkout(
        None,
        DiscoveredAsset("assets/gold/orders.sql", "gold.orders", header),
        checks=(
            DiscoveredCheck(
                "checks/gold/orders/c.sql", "gold.orders", "c", "/* lakana\nseverity: warn\n*/\n"
            ),
        ),
    )

    assert deprecated_key_warnings(checkout, keys) == [
        _warning("assets/gold/orders.sql:4", "columns.order_id.title", "columns.order_id.label"),
        _warning(
            "assets/gold/orders.sql:8", "columns.net.amount.title", "columns.net.amount.label"
        ),
        _warning("assets/gold/orders.sql:11", "measures.revenue.format", "measures.revenue.unit"),
        _warning("checks/gold/orders/c.sql:2", "severity", "on_failure"),
    ]


def test_a_translation_field_under_a_dotted_table_name_and_a_glossary_field_are_found() -> None:
    keys = (
        DeprecatedKey("translation", ("*", "grain"), SINCE, "*.granularity"),
        DeprecatedKey("translation", ("gold.fact_sales", "columns", "*", "title"), SINCE, "label"),
        DeprecatedKey("glossary", ("*", "synonyms"), SINCE, "*.aliases"),
    )
    french = (
        "gold.fact_sales:\n"
        "  label: Ventes\n"
        "  grain: Une ligne par vente\n"
        "  columns:\n"
        "    amount:\n"
        "      title: Montant\n"
        "silver.orders:\n"
        "  grain: Une ligne par commande\n"
    )
    glossary = (
        "net_revenue:\n"
        "  name: Net revenue\n"
        "  synonyms: [net sales]\n"
        "churn_rate:\n"
        "  name: Churn rate\n"
    )
    checkout = _checkout(
        None,
        translations=(DiscoveredTranslation("translations/fr.yaml", "fr", french),),
        glossary=(DiscoveredGlossaryFile("glossary/sales.yaml", glossary),),
    )

    assert deprecated_key_warnings(checkout, keys) == [
        _warning("translations/fr.yaml:3", "gold.fact_sales.grain", "gold.fact_sales.granularity"),
        _warning("translations/fr.yaml:6", "gold.fact_sales.columns.amount.title", "label"),
        _warning("translations/fr.yaml:8", "silver.orders.grain", "silver.orders.granularity"),
        _warning("glossary/sales.yaml:3", "net_revenue.synonyms", "net_revenue.aliases"),
    ]


def test_a_wildcard_path_of_a_translation_leaves_its_glossary_section_alone() -> None:
    text = "glossary:\n  grain:\n    name: Granularité\nsilver.orders:\n  grain: Une ligne\n"
    checkout = _checkout(
        None, translations=(DiscoveredTranslation("translations/fr.yaml", "fr", text),)
    )
    keys = (
        DeprecatedKey("translation", ("*", "grain"), SINCE, "*.granularity"),
        DeprecatedKey("translation", ("glossary", "*", "name"), SINCE, "glossary.*.label"),
    )

    assert deprecated_key_warnings(checkout, keys) == [
        _warning("translations/fr.yaml:3", "glossary.grain.name", "glossary.grain.label"),
        _warning("translations/fr.yaml:5", "silver.orders.grain", "silver.orders.granularity"),
    ]


def test_the_replacement_names_the_matched_job_under_an_override_too() -> None:
    config = (
        "jobs:\n  daily:\n    select: [gold.*]\n"
        "environments:\n  prod:\n    jobs:\n      daily:\n        select: [gold.a]\n"
    )
    keys = (DeprecatedKey("lakana.yaml", ("jobs", "*", "select"), SINCE, "jobs.*.tables"),)

    assert deprecated_key_warnings(_checkout(config), keys) == [
        _warning("lakana.yaml:3", "jobs.daily.select", "jobs.daily.tables"),
        _warning(
            "lakana.yaml:8",
            "environments.prod.jobs.daily.select",
            "environments.prod.jobs.daily.tables",
        ),
    ]


def test_a_project_without_lakana_yaml_or_the_key_has_no_warning() -> None:
    assert deprecated_key_warnings(_checkout(), KEYS) == []
    assert deprecated_key_warnings(_checkout("defaults:\n  tier: gold\n"), KEYS) == []
    unclosed = DiscoveredAsset("assets/a/b.sql", "a.b", "/* lakana\nowner: ana\n")
    assert deprecated_key_warnings(_checkout(None, unclosed), KEYS) == []


def test_matching_key_lines_follows_each_part_of_the_path() -> None:
    assert matching_key_lines(CONFIG, ("defaults", "layer")) == [(("defaults", "layer"), 3)]
    assert matching_key_lines(CONFIG, ("defaults", "tier")) == []
    assert matching_key_lines(CONFIG, ("name", "x")) == []
    assert matching_key_lines("? [x]\n: a\nb: c\n", ("*",)) == [(("b",), 3)]
    assert matching_key_lines("a: [", ("a",)) == []
    assert matching_key_lines(CONFIG, ()) == []


def test_a_renamed_setting_is_read_under_its_new_name() -> None:
    environ = {"LAKANA_OLD_RUN": "docker", "OTHER": "x"}

    warnings = read_renamed_settings(environ, RENAMED)

    assert environ == {"LAKANA_OLD_RUN": "docker", "LAKANA_RUN__RUNNER": "docker", "OTHER": "x"}
    assert warnings == [
        'The setting "LAKANA_OLD_RUN" is deprecated since 2026-12-07 and is removed in 1.0.0; use '
        '"LAKANA_RUN__RUNNER". Its value is read as LAKANA_RUN__RUNNER until then.'
    ]


def test_the_same_value_under_both_names_is_accepted() -> None:
    environ = {"LAKANA_OLD_RUN": "docker", "LAKANA_RUN__RUNNER": "docker"}

    assert len(read_renamed_settings(environ, RENAMED)) == 1
    assert read_renamed_settings({"LAKANA_RUN__RUNNER": "local"}, RENAMED) == []


def test_an_old_name_matches_in_any_letter_case() -> None:
    environ = {"lakana_old_run": "docker"}

    warnings = read_renamed_settings(environ, RENAMED)

    assert environ == {"lakana_old_run": "docker", "LAKANA_RUN__RUNNER": "docker"}
    assert warnings[0].startswith('The setting "lakana_old_run" is deprecated since 2026-12-07')
    with pytest.raises(SettingConflictError, match=r"^lakana_old_run and Lakana_Run__Runner are"):
        read_renamed_settings({"lakana_old_run": "docker", "Lakana_Run__Runner": "local"}, RENAMED)


def test_old_and_new_setting_both_set_refuses_start() -> None:
    environ = {"LAKANA_OLD_RUN": "docker", "LAKANA_RUN__RUNNER": "local"}

    with pytest.raises(SettingConflictError) as caught:
        read_renamed_settings(environ, RENAMED)

    assert str(caught.value) == (
        "LAKANA_OLD_RUN and LAKANA_RUN__RUNNER are both set, to different values. LAKANA_OLD_RUN "
        "is the old name of LAKANA_RUN__RUNNER: remove LAKANA_OLD_RUN and keep the value you want "
        "in LAKANA_RUN__RUNNER."
    )
    assert environ == {"LAKANA_OLD_RUN": "docker", "LAKANA_RUN__RUNNER": "local"}


def test_each_warning_is_logged_with_its_code(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("lakana_core.test_deprecation")
    with caplog.at_level(logging.WARNING, logger=logger.name):
        log_renamed_settings(logger, ["one 100%", "two"])

    assert [(r.getMessage(), getattr(r, "event", None)) for r in caplog.records] == [
        ("one 100%", "setting_deprecated"),
        ("two", "setting_deprecated"),
    ]
