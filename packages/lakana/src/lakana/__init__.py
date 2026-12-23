"""Lakana SDK: a typed Python client for the Lakana platform API.

Every set of values in an answer is open, unless the stability promise names it closed: run,
task and query statuses, kinds, states, reasons, codes, event types, formats, health signals and
the `code` of an error may each gain a value in a minor release. The SDK keeps a value it does
not know as the server sent it, a plain string, and never fails on it; such fields are typed
`str` for that reason. Treat a value you do not know as "other", as the [stability
promise](../stability.md#open-lists) asks of every client.
"""

from __future__ import annotations

from lakana._models import SavedQuery
from lakana._version import resolve_version
from lakana.ab_compare import compare_groups
from lakana.assets import (
    asset,
    batched,
    model_input,
    outcome_set,
    output_dir,
    prediction_columns,
    scoring_set,
    training_set,
)
from lakana.client import Client
from lakana.errors import (
    ArtifactCorrupt,
    AuthenticationError,
    BadRequest,
    ConfigError,
    Conflict,
    DeployFailed,
    Gone,
    InvalidResponse,
    JobStartsNotRecorded,
    LakanaConnectionError,
    LakanaError,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    Problem,
    QueryFailed,
    RateLimited,
    RequestTimeout,
    RunFailed,
    ServerBusy,
    ServerError,
    ServerTooOld,
    ValidationError,
)
from lakana.evaluation import compare, evaluate
from lakana.ml import Feature, Model, log_metrics, log_params
from lakana.resources.queries import ResultFileFormat

__version__ = resolve_version()

__all__ = [
    "ArtifactCorrupt",
    "AuthenticationError",
    "BadRequest",
    "Client",
    "ConfigError",
    "Conflict",
    "DeployFailed",
    "Feature",
    "Gone",
    "InvalidResponse",
    "JobStartsNotRecorded",
    "LakanaConnectionError",
    "LakanaError",
    "Model",
    "NotFound",
    "PayloadTooLarge",
    "PermissionDenied",
    "Problem",
    "QueryFailed",
    "RateLimited",
    "RequestTimeout",
    "ResultFileFormat",
    "RunFailed",
    "SavedQuery",
    "ServerBusy",
    "ServerError",
    "ServerTooOld",
    "ValidationError",
    "__version__",
    "asset",
    "batched",
    "compare",
    "compare_groups",
    "evaluate",
    "log_metrics",
    "log_params",
    "model_input",
    "outcome_set",
    "output_dir",
    "prediction_columns",
    "scoring_set",
    "training_set",
]
