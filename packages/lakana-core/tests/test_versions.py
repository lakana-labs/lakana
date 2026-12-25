"""The versions Lakana records: which it accepts, and its own."""

from __future__ import annotations

from importlib.metadata import version

import pytest

from lakana_core.versions import lakana_version, valid_version


@pytest.mark.parametrize("value", ["2.0.1", "0.25.1.dev123+g3ed17fd09", "v1.5-rc_1", "9" * 64])
def test_a_version_is_kept(value: str) -> None:
    """Releases and development builds alike."""
    assert valid_version(value) == value


@pytest.mark.parametrize(
    "value", ["", " 2.0", "2.0\n", ".5", "9" * 65, "<b>2</b>", "2.0 (old)", "\u0662", 2, None]
)
def test_what_is_no_version_is_dropped(value: object) -> None:
    """Too long, not a text, or with a character no version has."""
    assert valid_version(value) is None


def test_lakanas_own_version_is_the_installed_one() -> None:
    """Every package of a release has the same version."""
    assert lakana_version() == version("lakana-core")
