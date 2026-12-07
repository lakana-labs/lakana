"""Lakana SDK: a typed Python client for the Lakana platform API.

Some fields hold a value from a list that grows: run, task and query statuses, the reasons a run
or task waits (`waiting_for`), what started a run, table kinds and states, declared model kinds,
job states and trigger kinds, audit and notification event types, connection kinds, model
formats and input kinds, health signals and their words, search hit kinds, graph node and edge
kinds, the device sign-in state, failure codes and the `code` of an error. These lists are
open: a newer server may send a value this SDK does not know. The SDK keeps such a value as
the server sent it, a plain string, and never fails on it; the data class fields are typed `str`
for that reason. Treat a value you do not know as "other", as the [stability
promise](../stability.md#open-lists) asks of every client.
"""

from __future__ import annotations

from lakana._models import SavedQuery
from lakana._version import resolve_version
from lakana.assets import asset, batched, output_dir, scoring_set, training_set
from lakana.client import Client
from lakana.errors import (
    ArtifactCorrupt,
    AuthenticationError,
    ConfigError,
    Conflict,
    DeployFailed,
    InvalidResponse,
    JobStartsNotRecorded,
    LakanaConnectionError,
    LakanaError,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    QueryFailed,
    RunFailed,
    ServerError,
    ValidationError,
)
from lakana.ml import Feature, Model, log_metrics, log_params
from lakana.resources.queries import ResultFileFormat

__version__ = resolve_version()

__all__ = [
    "ArtifactCorrupt",
    "AuthenticationError",
    "Client",
    "ConfigError",
    "Conflict",
    "DeployFailed",
    "Feature",
    "InvalidResponse",
    "JobStartsNotRecorded",
    "LakanaConnectionError",
    "LakanaError",
    "Model",
    "NotFound",
    "PayloadTooLarge",
    "PermissionDenied",
    "QueryFailed",
    "ResultFileFormat",
    "RunFailed",
    "SavedQuery",
    "ServerError",
    "ValidationError",
    "__version__",
    "asset",
    "batched",
    "log_metrics",
    "log_params",
    "output_dir",
    "scoring_set",
    "training_set",
]
