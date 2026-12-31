"""Tests for the route `/metrics`: who may read it, what it says, and what it never says."""

from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import get_args
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, SecretStr, ValidationError
from scripts.test_support import metrics_world
from sqlalchemy import select
from sqlalchemy.orm import Session

import lakana_server.metrics
import lakana_server.ui
from lakana_core.models import AuditEvent, AuditEventType
from lakana_core.runs.metrics import Facts
from lakana_server.app import create_app
from lakana_server.errors import MetricsUnavailableError
from lakana_server.metrics import CACHE_SECONDS, MetricsReport
from lakana_server.openmetrics import FAMILIES, OPENMETRICS, PROMETHEUS_TEXT, Scrape, render
from lakana_server.settings import MetricsConfig, Settings, UiConfig
from tests.conftest import AUTH_HEADER, PUBLIC, write_ui_dist

TOKEN = "m" * 20 + "0123456789ab"
READ = {"Authorization": f"Bearer {TOKEN}"}
SCRAPE = Scrape(facts=metrics_world.FACTS, storage_reachable=True)


def _on(settings: Settings, **update: object) -> Settings:
    """Switch the metrics on.

    Parameters
    ----------
    settings
        The settings to start from.
    **update
        Further settings.

    Returns
    -------
    Settings
        A copy with `TOKEN`.
    """
    return settings.model_copy(update={"metrics": MetricsConfig(token=SecretStr(TOKEN)), **update})


@pytest.fixture
def scraped(settings: Settings) -> Iterator[TestClient]:
    """Provide a client of a server with metrics, on an instance full of names.

    Parameters
    ----------
    settings
        Configuration pointed at an isolated database.

    Yields
    ------
    TestClient
        A client for the running app.
    """
    with TestClient(create_app(_on(settings))) as client:
        with Session(client.app.state.engine) as session:
            metrics_world.fill(session)
        yield client


def _refusals(client: TestClient) -> list[dict]:
    """Read the details of the failed authentications the audit log holds.

    Parameters
    ----------
    client
        The client; its app's engine is used.

    Returns
    -------
    list of dict
        One per event.
    """
    failed = AuditEvent.event_type == AuditEventType.AUTHENTICATION_FAILED
    with Session(client.app.state.engine) as session:
        return list(session.scalars(select(AuditEvent.detail).where(failed)))


def _parse(text: str) -> dict[str, dict[str, float]]:
    """Read an OpenMetrics text strictly: whatever the format does not allow fails.

    Parameters
    ----------
    text
        The text.

    Returns
    -------
    dict
        The value by the sample's label set as it is written, by the sample's name.
    """
    assert text.endswith("\n# EOF\n") and text.count("# EOF") == 1
    assert "\r" not in text and text.isascii()
    samples: dict[str, dict[str, float]] = {}
    seen: set[str] = set()
    family = kind = ""
    for line in text.removesuffix("# EOF\n").splitlines():
        if meta := re.fullmatch(r"# (TYPE|UNIT|HELP) ([a-z][a-z0-9_]*) (\S.*)", line):
            word, name, rest = meta.groups()
            if word == "TYPE":
                assert name not in seen, f"{name} is written twice"
                seen.add(name)
                family, kind = name, rest
                assert kind in {"gauge", "gaugehistogram"}
                assert not name.endswith(("_total", "_created", "_bucket", "_count", "_sum"))
            assert name == family, "a family's lines stand together"
            if word == "UNIT":
                assert name.endswith(f"_{rest}")
            assert "\\" not in rest and '"' not in rest
            continue
        sample = re.fullmatch(
            r'([a-z_]+)(?:\{([a-z]+)="([^"\\\n]*)"\})? (\+Inf|\d+(?:\.\d+)?)', line
        )
        assert sample is not None, line
        name, label, value, number = sample.groups()
        assert name == (family if kind == "gauge" else f"{family}_bucket"), line
        assert (label == "le") is (kind == "gaugehistogram")
        labels = f"{label}={value}" if label else ""
        assert labels not in samples.setdefault(name, {}), f"{line}: twice"
        samples[name][labels] = float(number)
        if kind == "gaugehistogram":
            counts = list(samples[name].values())
            assert counts == sorted(counts), "each class holds the ones below it"
    for name, found in samples.items():
        if name.endswith("_bucket"):
            assert list(found)[-1] == "le=+Inf"
            bounds = [float(each.removeprefix("le=")) for each in found]
            assert bounds == sorted(set(bounds))
    return samples


def test_without_a_token_the_path_answers_like_any_unknown_path(client: TestClient) -> None:
    unknown = client.get("/metricz", headers=READ)
    answer = client.get("/metrics", headers=READ)

    assert (answer.status_code, answer.json()) == (unknown.status_code, unknown.json())
    assert answer.status_code == 404


def test_a_monitoring_system_reads_strict_openmetrics(scraped: TestClient) -> None:
    answer = scraped.get("/metrics", headers=READ)

    assert answer.status_code == 200
    assert answer.headers["content-type"] == OPENMETRICS
    assert answer.headers["cache-control"] == "no-store"
    samples = _parse(answer.text)
    assert samples["lakana_work_queued"] == {"kind=interactive": 2, "kind=pipeline": 3}
    assert samples["lakana_workers"] == {"state=alive": 2, "state=lost": 1}
    assert samples["lakana_recent_query_failures"]["cause=timeout"] == 1
    assert samples["lakana_recent_query_wait_seconds_bucket"]["le=+Inf"] == 4


def test_no_name_leaves_and_every_label_is_from_a_closed_list(scraped: TestClient) -> None:
    """The instance's texts all hold one word; a label's values are the ones the code lists."""
    text = scraped.get("/metrics", headers=READ).text

    assert metrics_world.NAME not in text.lower()
    allowed = {f"{f.label}={value}" for f in FAMILIES if f.label for value in f.values}
    for name, samples in _parse(text).items():
        if not name.endswith("_bucket"):
            assert set(samples) <= allowed | {""}, name


def test_the_older_text_holds_the_same_samples(scraped: TestClient) -> None:
    accept = {"Accept": "text/plain;version=0.0.4;q=1,*/*;q=0.1"}
    older = scraped.get("/metrics", headers={**READ, **accept})
    newer = scraped.get("/metrics", headers=READ)

    def samples(text: str) -> list[str]:
        """Leave out the lines about the metrics.

        Parameters
        ----------
        text
            An answer.

        Returns
        -------
        list of str
            Its samples.
        """
        return [line for line in text.splitlines() if not line.startswith("#")]

    assert older.headers["content-type"] == PROMETHEUS_TEXT
    assert samples(older.text) == samples(newer.text)
    types = set(re.findall(r"^# TYPE \S+ (\w+)$", older.text, re.MULTILINE))
    assert types == {"gauge"} and "# EOF" not in older.text and "# UNIT" not in older.text


def test_prometheus_which_accepts_both_gets_openmetrics(scraped: TestClient) -> None:
    accept = "application/openmetrics-text;version=1.0.0;q=0.5,text/plain;version=0.0.4;q=0.2"

    answer = scraped.get("/metrics", headers={**READ, "Accept": accept})

    assert answer.headers["content-type"] == OPENMETRICS


@pytest.mark.parametrize(
    "headers",
    [
        {},
        AUTH_HEADER,
        {"Authorization": TOKEN},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": f"Bearer {TOKEN[:-1]}"},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": b"Bearer \xff\xfe"},
        {"Cookie": f"lakana_session={TOKEN}"},
    ],
)
def test_no_other_credential_reads_the_metrics(scraped: TestClient, headers: dict) -> None:
    """Also not an administrator's token: only the metrics token opens the route."""
    answer = scraped.get("/metrics", headers=headers)

    assert answer.status_code == 401
    assert answer.json()["code"] == "metrics_token_required"
    assert TOKEN not in answer.text and "lakana_work" not in answer.text


def test_the_metrics_token_opens_nothing_else(scraped: TestClient) -> None:
    for path in ("/api/v1/whoami", "/api/v1/status", "/api/v1/environments", "/v1/namespaces"):
        assert scraped.get(path, headers=READ).status_code in {401, 404}, path
    assert scraped.get("/api/v1/whoami", headers=READ).status_code == 401


def test_refusals_are_recorded_at_a_limited_rate_that_hides_no_failed_sign_in(
    scraped: TestClient,
) -> None:
    wrong = {"Authorization": "Bearer lakana_pat_testkey_not-the-secret"}
    for _ in range(12):
        assert scraped.get("/metrics", headers=wrong).status_code == 401
    assert _refusals(scraped) == [{"key_id": "", "credential": "metrics"}] * 10

    assert scraped.get("/api/v1/whoami", headers=wrong).status_code == 401
    assert _refusals(scraped)[-1] == {"key_id": "testkey"}


def test_a_read_of_the_metrics_writes_no_event(scraped: TestClient) -> None:
    before = _refusals(scraped)
    with Session(scraped.app.state.engine) as session:
        events = len(session.scalars(select(AuditEvent.id)).all())
    scraped.get("/metrics", headers=READ)
    with Session(scraped.app.state.engine) as session:
        assert len(session.scalars(select(AuditEvent.id)).all()) == events
    assert _refusals(scraped) == before


def test_with_the_interface_on_a_scraper_may_use_an_internal_name(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The guard's Host check is for pages; the metrics are none, and never the interface's page."""
    monkeypatch.setattr(lakana_server.ui, "UI_DIST", write_ui_dist(tmp_path))
    ui = UiConfig(enabled=True)
    with TestClient(create_app(_on(settings, ui=ui)), base_url=PUBLIC) as client:
        assert client.get("/metrics", headers={**READ, "Host": "server:8000"}).status_code == 200
        assert client.get("/metrics", headers={"Accept": "text/html"}).status_code == 401
        assert client.post("/metrics", headers=READ).status_code == 405


def test_a_database_that_does_not_answer_is_a_failed_scrape_not_old_numbers(
    scraped: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failed() -> tuple[str, ...]:  # ruff: ignore[unused-async] -- stands in for an async check
        """Stand in for a readiness check whose database does not answer.

        Returns
        -------
        tuple of str
            What fails.
        """
        return ("database", "storage", "worker")

    monkeypatch.setattr(scraped.app.state.metrics, "_readiness", failed)

    answer = scraped.get("/metrics", headers=READ)

    assert answer.status_code == 503
    assert answer.json()["code"] == "metrics_unavailable"
    assert answer.headers["retry-after"] == "10"


async def _ready() -> tuple[str, ...]:  # ruff: ignore[unused-async] -- stands in for an async check
    """Stand in for a readiness check with nothing to say.

    Returns
    -------
    tuple of str
        Nothing.
    """
    return ()


def _reading(outcomes: list[Facts | Exception]) -> Callable[[], Facts]:
    """Build a read that gives one outcome after another, and fails when asked too often.

    Parameters
    ----------
    outcomes
        What it returns or raises, in order; taken out as it goes.

    Returns
    -------
    Callable
        The read.
    """

    def read() -> Facts:
        """Take the next outcome.

        Returns
        -------
        Facts
            The facts.
        """
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return read


def test_many_scrapers_cost_one_read(caplog: pytest.LogCaptureFixture) -> None:
    """A failure is kept as long as a success, and logged once, without the error's text."""
    outcomes: list[Facts | Exception] = [
        metrics_world.FACTS,
        OSError("password at host"),
        OSError("password at host"),
        metrics_world.FACTS,
    ]
    now = [0.0]

    async def scenario() -> None:
        """Ask in four periods of the cache."""
        report = MetricsReport(read=_reading(outcomes), readiness=_ready, clock=lambda: now[0])
        assert await asyncio.gather(*(report.scrape() for _ in range(5))) == [SCRAPE] * 5
        now[0] = CACHE_SECONDS - 0.1
        assert await report.scrape() == SCRAPE
        for period in (1, 2):
            now[0] = CACHE_SECONDS * period
            for _ in range(3):
                with pytest.raises(MetricsUnavailableError):
                    await report.scrape()
        now[0] = CACHE_SECONDS * 3
        assert await report.scrape() == SCRAPE

    asyncio.run(scenario())

    assert outcomes == []
    assert caplog.text.count("/metrics answers 503") == 1
    assert "password" not in caplog.text


def test_a_read_that_hangs_is_not_started_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lakana_server.metrics, "READ_SECONDS", 0.01)
    gate, started, now = threading.Event(), [], [0.0]

    def hang() -> Facts:
        """Wait until the test ends.

        Returns
        -------
        Facts
            The facts, when nobody waits any more.
        """
        started.append(1)
        gate.wait()
        return metrics_world.FACTS

    async def scenario() -> None:
        """Ask in three periods of the cache."""
        report = MetricsReport(read=hang, readiness=_ready, clock=lambda: now[0])
        for period in range(3):
            now[0] = CACHE_SECONDS * period
            with pytest.raises(MetricsUnavailableError):
                await report.scrape()

    try:
        asyncio.run(scenario())
    finally:
        gate.set()
    assert len(started) == 1


def test_a_number_nobody_knows_is_left_out_and_a_missing_scheduler_is_infinitely_old() -> None:
    unknown = replace(
        metrics_world.FACTS, memory_highest_ratio=None, scheduler_silence_seconds=None
    )

    samples = _parse(render(Scrape(facts=unknown, storage_reachable=False)))

    assert "lakana_worker_memory_highest_ratio" not in samples
    assert samples["lakana_scheduler_heartbeat_age_seconds"] == {"": float("inf")}
    assert samples["lakana_storage_reachable"] == {"": 0}


@pytest.mark.parametrize(
    "value", ["short", "lakana_pat_abcdefgh_0123456789abcdefghijklmnop", "a b" * 20, "ä" * 40]
)
def test_a_weak_or_borrowed_token_stops_the_start(value: str) -> None:
    with pytest.raises(ValidationError, match="LAKANA_METRICS__TOKEN") as refused:
        MetricsConfig(token=SecretStr(value))
    assert value not in str(refused.value)


@pytest.mark.parametrize("value", ["", "  "])
def test_an_empty_token_is_none(value: str) -> None:
    """Compose passes an unset variable as an empty one."""
    assert MetricsConfig(token=SecretStr(value)).token is None


def _secret_settings(model: type[BaseModel] = Settings, path: tuple[str, ...] = ()) -> Iterator:
    """Find the settings that are secrets, from their types.

    Parameters
    ----------
    model
        A section of the settings.
    path
        Its place in them.

    Yields
    ------
    tuple of str
        The place of a `SecretStr`.
    """
    for name, field in model.model_fields.items():
        for kind in (field.annotation, *get_args(field.annotation)):
            if kind is SecretStr:
                yield (*path, name)
            elif isinstance(kind, type) and issubclass(kind, BaseModel):
                yield from _secret_settings(kind, (*path, name))


# A master key's form, so that the setting for it takes it; "+", "/" and "=" are encoded in a URL.
SECRET = "ab+/" * 10 + "abc="
IN_A_URL = f"http://user:{quote(SECRET, safe='')}@proxy.example:3128"
SECRET_SETTINGS = sorted(set(_secret_settings()) - {("metrics", "token")})


def test_the_settings_that_are_secrets_are_found() -> None:
    assert {("secrets", "master_key"), ("oidc", "client_secret")} <= set(SECRET_SETTINGS)
    assert len(SECRET_SETTINGS) >= 7


@pytest.mark.parametrize("path", SECRET_SETTINGS, ids="__".join)
def test_the_token_is_no_other_secret_of_the_server(path: tuple[str, ...]) -> None:
    """Every setting that is a secret by its type, so also one that is added later."""
    section, field = path
    is_url = field.endswith(("proxy", "url"))
    others = {
        "database": {"url": "sqlite://"},
        "ui": {"enabled": True, "public_url": "https://lakana.example"},
        "oidc": {"issuer": "https://id.example", "client_id": "a", "client_secret": "b"},
    }
    others[section] = {**others.get(section, {}), field: IN_A_URL if is_url else SECRET}
    Settings.model_validate({**others, "metrics": {"token": TOKEN}})

    with pytest.raises(ValidationError, match="secret of its own") as refused:
        Settings.model_validate({**others, "metrics": {"token": SECRET}})
    assert f"LAKANA_{section}__{field}".upper() in str(refused.value)
    assert SECRET not in str(refused.value) and quote(SECRET, safe="") not in str(refused.value)


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql+pg8000://lakana:{quote(SECRET, safe='')}@db.example/lakana",
        f"postgresql+pg8000://db.example/lakana?password={quote(SECRET, safe='')}",
    ],
)
def test_the_token_is_not_the_password_of_the_database(url: str) -> None:
    with pytest.raises(ValidationError, match="secret in LAKANA_DATABASE__URL") as refused:
        Settings.model_validate({"database": {"url": url}, "metrics": {"token": SECRET}})
    assert SECRET not in str(refused.value) and quote(SECRET, safe="") not in str(refused.value)


def test_the_token_is_never_shown(settings: Settings) -> None:
    assert TOKEN not in repr(_on(settings))
