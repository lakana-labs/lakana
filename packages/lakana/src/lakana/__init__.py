"""Lakana SDK: a typed Python client for the Lakana platform API."""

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
