"""The libraries of models for the tests that need them: there, skipped, or a failure.

They take about 280 MB, so they are in the dependency groups `models` and `forecasting` and not in
`dev`. A test module asks for each with `needs`; without the group it is skipped, except in the CI
step that owns it, which sets ``LAKANA_TEST_MODELS=1``: there a missing library fails.
"""

from __future__ import annotations

import importlib
import os
from typing import Any

import pytest

REQUIRED = "LAKANA_TEST_MODELS"
"""Set to ``1`` where a missing library is a failure."""


def needs(name: str, group: str = "models") -> Any:  # ruff: ignore[any-type]
    """Import a library a test module needs, or skip the module.

    Parameters
    ----------
    name
        The library's module.
    group
        The dependency group that brings it.

    Returns
    -------
    Any
        The module; not typed, because the type check runs without the group.
    """
    try:
        return importlib.import_module(name)
    except ImportError as exc:
        said = f"{exc}; these tests need the dependency group `{group}`"
        if os.environ.get(REQUIRED) == "1":
            pytest.fail(f"{said}, which {REQUIRED}=1 says is there", pytrace=False)
        pytest.skip(f"{said}: uv run --group {group} pytest <file>", allow_module_level=True)
