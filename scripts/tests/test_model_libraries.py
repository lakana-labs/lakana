"""Tests that need a model library are skipped without it, and fail in the CI step for them."""

from __future__ import annotations

import json

import pytest

from scripts.test_support.model_libraries import needs


def test_a_library_that_is_there_is_returned() -> None:
    assert needs("json") is json


def test_a_missing_library_skips_with_the_command_that_brings_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LAKANA_TEST_MODELS", raising=False)
    with pytest.raises(pytest.skip.Exception, match=r"uv run --group forecasting pytest"):
        needs("lakana_no_such_library", "forecasting")


def test_a_missing_library_fails_where_ci_says_it_is_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LAKANA_TEST_MODELS", "1")
    with pytest.raises(pytest.fail.Exception, match="dependency group `models`"):
        needs("lakana_no_such_library")
