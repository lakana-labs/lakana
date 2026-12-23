"""Tests for the package index fixture: two indexes never share a URL."""

from __future__ import annotations

from index_fixture import Index, serving


def test_two_indexes_on_one_port_get_different_urls() -> None:
    """A reused ephemeral port must not make two tests register the same URL."""
    with serving() as first:
        one = first.registered.url()
        two = Index(first.registered.server).url()
        assert first.registered.port == Index(first.registered.server).port
        assert one != two
