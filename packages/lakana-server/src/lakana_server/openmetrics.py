"""The metrics of the route `/metrics`: their names, and how they are written as text.

`FAMILIES` is the whole list, and a promise from v1.0.0 (`docs/site/reference/stability.md`): a
name, its unit, its label and what it counts stay; a family or a label value may be added.
`docs/site/reference/metrics.md` lists them, and `scripts/tests/test_metrics_doc.py` compares.

A label's values are written out here or come from an enumeration of the code, never from a stored
text: a name a person chose must not reach a monitoring system.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

from lakana_core.runs.metrics import ENDED, KINDS, QUERY_FAILURE_CAUSES, Facts, Spread

OPENMETRICS = "application/openmetrics-text; version=1.0.0; charset=utf-8"
"""The content type of the OpenMetrics text format."""

PROMETHEUS_TEXT = "text/plain; version=0.0.4; charset=utf-8"
"""The content type of the text format OpenMetrics grew out of."""


@dataclass(frozen=True)
class Scrape:
    """What one answer is made from.

    Parameters
    ----------
    facts
        What the database says of the instance.
    storage_reachable
        Whether this server reaches the storage of every environment it checks.
    """

    facts: Facts
    storage_reachable: bool


@dataclass(frozen=True)
class Family:
    """One metric.

    Parameters
    ----------
    name
        Its name; it ends in the unit, when there is one.
    about
        One sentence for the person who reads it in a monitoring system.
    read
        Its values: one number, `None` for a number nobody knows now, one number per value of the
        label, or a spread over classes.
    label
        The name of its label, if it has one.
    values
        Every value the label can have.
    unit
        Its unit, if it has one.
    """

    name: str
    about: str
    read: Callable[[Scrape], float | Mapping[str, float] | Spread | None]
    label: str | None = None
    values: tuple[str, ...] = ()
    unit: str | None = None


_RECENT_QUERIES = "Queries of people and programs, not of pipeline tasks, that ended"

FAMILIES = (
    Family(
        "lakana_work_queued",
        "Queries, tasks and deploys that wait for a worker.",
        lambda scrape: {kind: work.queued for kind, work in scrape.facts.work.items()},
        label="kind",
        values=KINDS,
    ),
    Family(
        "lakana_work_oldest_wait_seconds",
        "How long the longest-waiting query, task or deploy has waited, in steps of 10 seconds.",
        lambda scrape: {k: work.oldest_wait_seconds for k, work in scrape.facts.work.items()},
        label="kind",
        values=KINDS,
        unit="seconds",
    ),
    Family(
        "lakana_work_running",
        "Queries, tasks and deploys that run now; a query of a task is part of the task.",
        lambda scrape: {kind: work.running for kind, work in scrape.facts.work.items()},
        label="kind",
        values=KINDS,
    ),
    Family(
        "lakana_worker_slots",
        "How many queries, tasks and deploys the alive workers can run at once.",
        lambda scrape: {kind: work.slots for kind, work in scrape.facts.work.items()},
        label="kind",
        values=KINDS,
    ),
    Family(
        "lakana_workers",
        "Workers that report in, and workers that stopped doing so within the last hour.",
        lambda scrape: {"alive": scrape.facts.workers_alive, "lost": scrape.facts.workers_lost},
        label="state",
        values=("alive", "lost"),
    ),
    Family(
        "lakana_worker_memory_highest_ratio",
        "The largest share of its memory limit that an alive worker uses.",
        lambda scrape: scrape.facts.memory_highest_ratio,
        unit="ratio",
    ),
    Family(
        "lakana_scheduler_heartbeat_age_seconds",
        "How long ago the worker with the scheduler role reported, in steps of 10 seconds; +Inf "
        "when no worker has it.",
        lambda scrape: (
            math.inf
            if scrape.facts.scheduler_silence_seconds is None
            else scrape.facts.scheduler_silence_seconds
        ),
        unit="seconds",
    ),
    Family(
        "lakana_storage_reachable",
        "1 when the server that answers reaches the object storage, 0 when it does not.",
        lambda scrape: int(scrape.storage_reachable),
    ),
    Family(
        "lakana_recent_runs",
        "Runs that ended in the last 10 minutes.",
        lambda scrape: scrape.facts.runs,
        label="status",
        values=ENDED,
    ),
    Family(
        "lakana_recent_run_duration_seconds",
        "How long the runs took that ended in the last 10 minutes.",
        lambda scrape: scrape.facts.run_seconds,
        unit="seconds",
    ),
    Family(
        "lakana_recent_queries",
        f"{_RECENT_QUERIES} in the last 10 minutes.",
        lambda scrape: scrape.facts.queries,
        label="status",
        values=ENDED,
    ),
    Family(
        "lakana_recent_query_failures",
        f"{_RECENT_QUERIES} with an error in the last 10 minutes, by its cause.",
        lambda scrape: scrape.facts.query_failures,
        label="cause",
        values=QUERY_FAILURE_CAUSES,
    ),
    Family(
        "lakana_recent_query_duration_seconds",
        "How long the queries ran that ended in the last 10 minutes, without their wait.",
        lambda scrape: scrape.facts.query_seconds,
        unit="seconds",
    ),
    Family(
        "lakana_recent_query_wait_seconds",
        "How long the queries that ended in the last 10 minutes had waited for a worker.",
        lambda scrape: scrape.facts.query_wait_seconds,
        unit="seconds",
    ),
)
"""Every metric, in the order they are written."""


def _number(value: float) -> str:
    """Write a number as both formats do.

    Parameters
    ----------
    value
        The number.

    Returns
    -------
    str
        `+Inf` for infinity, else Python's shortest exact form.
    """
    return "+Inf" if value == math.inf else str(value)


def _lines(family: Family, scrape: Scrape, *, openmetrics: bool) -> Iterator[str]:
    """Write one metric.

    Parameters
    ----------
    family
        The metric.
    scrape
        What to write its values from.
    openmetrics
        Whether to write OpenMetrics, which knows units and gauge histograms, or the older text.

    Yields
    ------
    str
        Its lines; none when its value is not known now.
    """
    value = family.read(scrape)
    if value is None:
        return
    name, kind = family.name, "gauge"
    samples: list[tuple[str, float]]
    if isinstance(value, Spread):
        bounds = [_number(bound) for bound in (*value.bounds, math.inf)]
        labels = [f'{name}_bucket{{le="{bound}"}}' for bound in bounds]
        samples = list(zip(labels, value.counts, strict=True))
        if openmetrics:
            kind = "gaugehistogram"
        else:
            name = f"{name}_bucket"
    elif isinstance(value, Mapping):
        samples = [(f'{name}{{{family.label}="{key}"}}', value[key]) for key in family.values]
    else:
        samples = [(name, value)]
    yield f"# TYPE {name} {kind}"
    if openmetrics and family.unit is not None:
        yield f"# UNIT {name} {family.unit}"
    yield f"# HELP {name} {family.about}"
    for sample, number in samples:
        yield f"{sample} {_number(number)}"


def render(scrape: Scrape, *, openmetrics: bool = True) -> str:
    """Write every metric as text.

    Parameters
    ----------
    scrape
        What to write the values from.
    openmetrics
        Whether to write OpenMetrics or the older Prometheus text, which holds the same samples.

    Returns
    -------
    str
        The answer's body.
    """
    lines = [line for f in FAMILIES for line in _lines(f, scrape, openmetrics=openmetrics)]
    if openmetrics:
        lines.append("# EOF")
    return "\n".join(lines) + "\n"


def wants_openmetrics(accept: str) -> bool:
    """Choose the format by the request's `Accept` header.

    Parameters
    ----------
    accept
        The header; empty when there is none.

    Returns
    -------
    bool
        `False` only for a client that names `text/plain` and not OpenMetrics.
    """
    lowered = accept.lower()
    return "application/openmetrics-text" in lowered or "text/plain" not in lowered
