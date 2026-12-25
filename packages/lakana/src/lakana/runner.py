"""The task harness: `python -m lakana.runner` runs one Python asset.

The worker starts this module inside the task's venv, with the unpacked
repository as working directory, and writes one JSON task description to
stdin. The harness is an ordinary SDK client holding the task's token: it
reads each declared table input through the query API, downloads each artifact
input through `client.artifacts` into the attempt's private directory, calls the
asset function, validates what it returned and uploads it: a DataFrame through
the Arrow replace route, or, for an asset declared ``output="artifact"``, the
file or directory inside `lakana.output_dir()` that it returned, through
`client.artifacts.upload`. It never touches the database or the object store,
and it never prints the token.

The description is version 2, 3, 4, 5, 6 or 7. Version 2 is version 1's keys plus ``output``
(``"table"`` or ``"artifact"``), ``input_kinds`` (every input to ``"table"`` or
``"artifact"``), ``input_versions`` (exactly the artifact inputs, each to the
version the worker resolved) and ``work_dir`` (the attempt's private directory:
absolute, owned by this user, not accessible to group or others). The harness
creates ``<work_dir>/inputs`` (0700) when an input is an artifact and
``<work_dir>/output`` (0700) for an artifact asset. Version 3 adds ``write``
(``"replace"``, ``"append"``, ``"merge"`` or ``"history"``), ``key`` (the key's columns,
empty unless ``write`` is ``"merge"`` or ``"history"``), ``watermark`` (``null`` or
``{"column": str, "value": str | null}``, the value in the worker's ``<type>:<value>``
form) and ``connections`` (each declared connection's name to an object with at least its
``kind``); the worker sends it only to an asset that uses one of them, and a version 2
document replaces. Version 4 is version 3 with ``write`` ``"history"``, a ``key`` (the
natural key) and ``history`` (``{"valid_from": str | null, "close_missing": bool}``); the
worker sends it only to a history asset. Version 5 is version 4's keys (``history`` only for a
history asset, the write keys always) plus ``training_sets``: each training set's parameter (never
also one of ``inputs``) to ``{"sql": str, "tables": [str, ...]}``, the point-in-time read the
worker built from the frozen manifest and every table it reads (the spine and each feature table);
the worker sends it only to an asset with a training set. The harness runs that SQL through the
query API with the task's token, so the run principal's grants, row filters and masks apply as
for any input, hands the result to the function as one DataFrame, and names every table of it as
a source in lineage. Version 6 is version 5's keys (``training_sets`` only for an asset with one)
plus ``batched`` (the input read in batches, an input or a training set, to the rows of one
batch: at most one entry) and ``yields`` (whether the function yields its result in batches);
the worker sends it only to an asset that uses one of them. A batched input is submitted with
``batch_rows``, and the function's parameter gets an iterable that fetches one part of the result
at a time; a failure while fetching a later part is reported at phase ``inputs``. What a
generator yields is sent part by part through `client.tables.begin_upload` (a replace, or an
append to a table that exists) and committed once; a failure aborts the upload.
Version 7 is sent only to an asset that trains a model, and only it says ``output: "model"``:
version 6's keys (``batched`` and ``yields`` always), each training set with its ``spine``,
``time`` and ``features`` (each feature table's ``table``, ``key``, ``time`` and the ``columns``
its read takes), and ``skops_trusted`` (the type names skops may load beyond its defaults). The
function returns a `lakana.Model`; `lakana.log_metrics` and `lakana.log_params` collect into a log
that is open only while it runs. The harness saves the model into a new directory inside
``<work_dir>/output`` (which `lakana.output_dir()` does not hand out) in its format, and stores
that one file with `client.models.store` and the training record: the features with the types of
the training set's result, each training set's tables and columns, the query runs of each read,
the params and the metrics. A version 7 document may also carry ``outcome_sets``: each outcome
set's parameter (never an input, a training set or a scoring set) to ``{"sql": str, "tables":
[str, ...]}``, the read the worker built for the run's time and its spine and outcome table; the
harness runs it as it runs a training set's read and names both tables as sources in lineage.
A version 3, 4, 5, 6 or 7 document may carry ``files_read_path``: the absolute path of a JSON file
``{"files": [...]}`` the worker wrote, the files the asset's table recorded as read within
30 days of its watermark (`lakana.ingest.files.read` reads late files against it). An append
or a merge sends what its `files.read` calls read with the upload, as the schema metadata
``lakana.files_read``.
Every version may carry ``evolve_schema`` (``true`` when the asset says
``@asset(evolve_schema=True)``; the worker sends it only then): a replace then lets the table
take the result's schema.

An append uploads with `client.tables.append` against ``expected_snapshot_id`` (the
snapshot the worker read the watermark from), except on a first run (``"none"``), which
creates the table with `client.tables.replace`; a merge always uses `client.tables.merge`,
which creates a missing table after the same key checks; a history write always uses
`client.tables.history`. An append, merge or history write (without ``close_missing``) whose
function returned no rows (or no columns) on a table that exists uploads nothing and
succeeds with ``rows`` 0. The function gets an `lakana.context.AssetContext` as its
parameter ``ctx`` when it declares one (unless the project version is from before
``ctx`` was reserved and names an input so), and `lakana.context.current` holds the
attempt's client and connections until the result record is written.

The result record is one JSON object. ``{"status": "succeeded",
"snapshot_id": text | null, "rows": int}`` after a table upload, ``{"status":
"succeeded", "output": "artifact", "version": int, "manifest_sha256": str}`` after an
artifact upload, the same with ``"output": "model"`` after a model's; otherwise
``{"status": "failed", "error_type": str, "message": str, "retryable": bool,
"phase": "load" | "inputs" | "function" | "validate" | "upload", "conflict":
bool, "permission_denied": bool}``. `phase` says where the failure came from. `message` is the
exception's text, prefixed with its class name when the repository's own code raised it
(phases ``load`` and ``function``). `conflict` is true only
when the upload call itself raised the SDK's `Conflict`, or the refusal of one more open
table upload (the code ``table_uploads_open``), so an exception
the user's function raises (even one named `Conflict`) never reads as one;
`permission_denied` is true only when the server refused the run's principal the harness's own
read of an input (phase ``inputs``: a table, a training set or an artifact version) or its
write of the result (phase ``upload``);
`error_type` is the exception's class name, for display only. A failed record also has
``"failure_connection": str`` when the exception is an error of `lakana.ingest` that names its
connection (`IngestError.connection`); the worker keeps it only for a connection the asset
declares.

polars is imported inside functions only, so the SDK and CLI work without
the `lakana[assets]` extra.
"""

from __future__ import annotations

import ast
import contextlib
import copy
import ctypes
import datetime as dt
import errno
import importlib.util
import inspect
import json
import math
import os
import re
import shutil
import signal
import stat
import sys
import tempfile
import traceback
import types
import unicodedata
import zlib
from collections.abc import Callable, Collection, Generator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, TextIO, cast

import pyarrow as pa

from lakana import _ab, _usage, context
from lakana._arrow import (
    cast_timestamp_ns_columns_to_us,
    normalize_view_columns,
    schema_to_columns,
)
from lakana._artifact_harness import (
    INPUT_REFUSED_HINT,
    ArtifactInputError,
    InputError,
    InvalidResult,
    Output,
    Workspace,
    WorkspaceError,
    fetch_artifact,
    make_workspace,
    pin,
    upload_pinned,
)
from lakana._artifact_manifest import (
    ManifestError,
    StoredManifestDamaged,
    StoredManifestInvalid,
    shown,
)
from lakana._model_formats import (
    MAX_FEATURES,
    MAX_PARAMS,
    PICKLE_NOT_ALLOWED,
    SavedModel,
    choose_format,
    library_warning,
    load_model,
    save_model,
)
from lakana.assets import (
    ASSET_ATTRIBUTE,
    DECIMALS_MODES,
    MAX_BATCH_ROWS,
    MAX_SHADOWS,
    MIN_BATCH_ROWS,
    POINTER_PATTERN,
    RESERVED_POINTERS,
    WRITE_CHOICES,
    AssetSpec,
    _unsafe,
)
from lakana.client import Client
from lakana.context import (
    MAX_ETAG,
    MAX_FILES_READ,
    WATERMARK_TAGS,
    AssetContext,
    ReadFile,
    RunInfo,
    WatermarkValue,
    decode_watermark,
)
from lakana.errors import (
    AuthenticationError,
    Conflict,
    LakanaError,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    QueryFailed,
    RateLimited,
    ValidationError,
)
from lakana.ingest import _connections
from lakana.ingest._errors import IngestError
from lakana.ingest._read_set import MAX_NAME_LENGTH
from lakana.ml import LOGGED_TWICE, TOO_MANY, Feature, Model
from lakana.resources.tables import TableUpload, _sending_files_read

if TYPE_CHECKING:
    import polars as pl  # lazy: the SDK works without the assets extra

    _DataType = pl.DataType | pl.datatypes.DataTypeClass

DESCRIPTION_VERSIONS = (2, 3, 4, 5, 6, 7)
"""The task description versions this harness reads; the worker sends 3, 4, 5, 6 or 7 only when
needed (4 for a history asset, 5 for an asset with a training set, 6 for an asset that reads or
writes in batches, 7 for an asset that trains a model)."""
MODEL_DESCRIPTION_VERSION = 7
"""The description version of an asset that trains a model (``output: "model"``)."""
COMPOSITE_KEY_MAX_ROWS = 5_000
"""Most rows a merge on a key of several columns takes; the server refuses more, and this
harness says so first, in words a Python asset can act on."""
MAX_INPUT_VERSION = 2**31 - 1
"""The largest artifact version a description may name (the catalog stores a 32-bit integer)."""
_PARAMETER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
"""A parameter name that may become a directory name: an ASCII identifier."""
_KINDS = ("table", "artifact", "model")
_OUTPUTS = ("table", "artifact", "model")
_NOTHING_TO_CREATE = (
    "the asset returned no columns, so there is nothing to create {table} from; its source had "
    "no data yet (check the pattern or the query); the first run must find data"
)
"""Why a first append or merge without columns fails: a table needs its columns."""
_NOTHING_TO_CLOSE = (
    "the asset returned no columns, and `close_missing=True` would close every open version of "
    "{table}; nothing was written. If the source really is empty, remove `close_missing=True` "
    "from `@asset(...)` for this run"
)
"""Why a history asset with `close_missing` and no columns fails on a table that exists."""
_READER = (
    "the asset returned a pyarrow RecordBatchReader; read it with `.read_all()` and return the "
    "table"
)
MAX_ERROR_MESSAGE_CHARS = 2000
"""Longest `message` in a result record; the worker stores it as the task's error."""

_MODULE_NAME = "lakana_asset"
_SERVER_ADVICE = " Pass evolve_schema"
"""Where the server's schema-mismatch text starts advising its own spelling of the option; a
Python asset gives it as ``@asset(evolve_schema=True)``."""
_INPUT_HINT = (
    " An input is read whole into memory: if it is too large, narrow it with an upstream SQL "
    "asset (for example a view) and declare that as the input."
)
_MEMORY_HINT = (
    " The worker ran out of memory reading it: narrow the input with an upstream SQL asset "
    "(for example a view) and declare that as the input, or ask the operator to raise the "
    "memory limit that the message above names."
)
"""What to do when an input read ran out of memory."""
_TRAINING_SET_SIZE_HINT = (
    " A training set is read whole into memory: if it is too large, use a smaller spine "
    "(fewer rows or a narrower time range) or fewer features or columns."
)
"""What to do when a training set's read is over the query result limit; it has no upstream
SQL asset to narrow."""
_TRAINING_SET_MEMORY_HINT = (
    " The worker ran out of memory reading it: use a smaller spine (fewer rows or a "
    "narrower time range) or fewer features or columns, or ask the operator to raise the "
    "memory limit that the message above names."
)
"""What to do when a training set's read ran out of memory."""
_TRAINING_SET_REFUSED_HINT = (
    " The run's principal needs READ_TABLE on each of these tables, and each must be named "
    "in the training set: ask an administrator of the environment to grant READ_TABLE on the "
    "table it may not read (lakana grant create), or remove that table from the training set."
)
"""What to do when a training set's read was refused: the refusal does not say which table."""
_RUN_REFUSED_HINTS = {
    "The submitting principal no longer exists.": (
        " The run's principal no longer exists: ask an administrator of the environment to "
        "bind another run principal (lakana deployments set-run-as)."
    ),
    "Principal is no longer active.": (
        " The run's principal is deactivated, which cannot be undone: ask an administrator of "
        "the environment to bind another run principal (lakana deployments set-run-as)."
    ),
    "Task token no longer valid.": (
        " The run's task token stopped being valid before the read ran (it was revoked or "
        "expired, or the run's principal was deactivated): run the task again, and if it is "
        "refused the same way, ask an administrator of the environment whether the run's "
        "principal is still active; if it is not, ask them to bind another run principal "
        "(lakana deployments set-run-as)."
    ),
}
"""What to do when the worker refused the whole read for its principal or its token.

These refusals carry the cause ``permission_denied`` too, but no grant on a table would help;
the worker's messages (`lakana_worker.pipeline`) are told apart by their words, and a test keeps
the two in step.
"""
_TRAINING_SET_HINT = (
    " Check that the spine's time column and each feature table's time are a date or a "
    "timestamp, and that the spine has every feature table's key columns."
)
"""What to check when a training set's read failed in the query engine (not on a refusal, a
missing table, a timeout or a cause with its own hint)."""
_NO_TRAINING_SET_HINT = frozenset(
    {"not_found", "permission_denied", "result_too_large", "out_of_memory", "timeout", "cancelled"}
)
"""Causes of a failed training-set read that the time and key hint does not explain."""
_INPUT_SIZE_HINTS = {"result_too_large": _INPUT_HINT, "out_of_memory": _MEMORY_HINT}
"""The hint for an input read that was too large or ran out of memory, by its cause."""
_TRAINING_SET_SIZE_HINTS = {
    "result_too_large": _TRAINING_SET_SIZE_HINT,
    "out_of_memory": _TRAINING_SET_MEMORY_HINT,
}
"""The hint for a training-set read that was too large or ran out of memory, by its cause."""
SCORING_SET_DUPLICATE = (
    "Scoring set `{parameter}`: column `{column}` appears more than once (from the spine and the "
    "model's features); rename the column in the spine's asset, or score from a spine without it"
)
"""Why a scoring set's rows that hold a column twice are refused."""
TRAINING_SET_DUPLICATE = (
    "Training set `{parameter}`: column `{column}` appears more than once (from the spine and a "
    "feature table, or from two feature tables); take the columns you need by name "
    "(`table.column`), or rename one in its asset"
)
"""Why a training set whose read gives one column name twice (ignoring case) is refused."""
OUTCOME_SET_DUPLICATE = (
    "Outcome set `{parameter}`: it adds the column `{column}`, which the spine already has "
    "(names are compared ignoring case); choose another `name=`, or rename the spine's column"
)
"""Why an outcome set whose spine holds a column it adds is refused at run time: the deploy
checks this only when it knows the spine's columns (outcome_column_clash)."""
_TRAINING_SETS_SHAPE = (
    "task description: training_sets must map each training set's parameter to its read "
    "(sql and the tables it reads)"
)
"""Why a version 5 document's ``training_sets`` is refused; never contains a value."""
_MODEL_TRAINING_SET_SHAPE = (
    "task description: a version 7 training set must name its spine, its time and each feature "
    "table with its key, time and columns"
)
"""Why a version 7 document's training set is refused; never contains a value."""
_BATCHED_SHAPE = (
    "task description: batched must map one input's parameter to the rows of one batch "
    f"({MIN_BATCH_ROWS} to {MAX_BATCH_ROWS})"
)
"""Why a version 6 document's ``batched`` is refused; never contains a value."""
BATCHES_READ_ONCE = (
    "input {parameter!r} arrives in batches and can be read once; keep what you need from each "
    "batch, or read the input whole (without lakana.batched)"
)
"""Why a batched input is refused a second loop: its parts are fetched once, never kept."""
BATCH_SCHEMA_CHANGED = (
    "batch {number} has other columns than batch 0: {difference}. Yield the same columns, in the "
    "same order and with the same types, from every batch"
)
"""Why a yielded batch is refused before anything is committed."""
NO_BATCHES = (
    "the asset yielded no batches, so the columns of {table} are not known; yield at least one "
    "DataFrame (it may have no rows)"
)
"""Why a generator that yields nothing cannot create or replace its table."""
NOTHING_YIELDED = (
    "the asset yielded no columns, so there is nothing to create {table} from; its source had "
    "no data yet (check the pattern or the query); the first run must find data"
)
"""Why a first append whose batches have no columns fails: a table needs its columns."""
BATCH_NO_COLUMNS = (
    "batch {number} has no columns; yield a DataFrame with the table's columns (it may have no "
    "rows)"
)
"""Why a batch without columns is refused when the write replaces the table."""
NULL_COLUMN = (
    "column `{column}` of {where} holds only nulls, so its type is not known; give it a type, "
    "for example pl.lit(None, dtype=pl.String) or pl.Series(values, dtype=pl.Int64)"
)
"""Why a column of type ``null`` is refused where nothing gives it a type: a whole result or
batch 0 (a later batch takes batch 0's type)."""
NULL_COLUMN_ADDED = (
    "column `{column}` of {where} holds only nulls and is not a column of batch 0; yield the "
    "same columns from every batch: leave it out, or give batch 0 the column too"
)
"""Why a later batch's column of type ``null`` that batch 0 lacks is refused: no type would
help, the batch's columns differ."""
STOPPED = "the task was stopped (SIGTERM) before it finished"
"""The message of a run stopped with ``SIGTERM``: by the worker (a cancel or the timeout), whose
own stop then decides the outcome, or by anyone else (an operator, a service manager), when this
record does and another attempt may run."""
BATCH_NULLS = (
    "batch {number} has null values in column `{column}`, which batch 0 declares not null; "
    "fill them (for example with fill_null), or declare the column nullable in batch 0"
)
"""Why a later batch is refused that has nulls in a column batch 0's schema declares not null."""
_UPLOADS_OPEN = "table_uploads_open"
"""The server's code for too many open table uploads of the principal. Such a refusal of the write
is recorded like a conflict, so the worker tries the task once more at once, uncounted; no other
429 is."""
_TASK_MEMORY_HINT = (
    " The task ran out of memory: use less data (narrow the inputs with an upstream SQL asset, "
    "or work in smaller pieces), or run it on a machine or in a container with more memory."
)
"""What to do about a `MemoryError` in user code: the machine or container had none left."""
_TYPE_ERROR_HINT = (
    "\nThis error is almost always a mistake in the asset's code, so it "
    "is not retried. Fix the function, deploy, and run again."
)
"""What to do about a `TypeError` raised by the asset's function: almost always a code mistake."""
_PERMANENT_QUERY_CAUSES = frozenset({"not_found", "permission_denied", "result_too_large"})
"""Causes of a failed input read that repeat on every attempt. The harness writes its own
`SELECT`, so `invalid_query` there is not the user's SQL and stays retryable, as does
`out_of_memory` (another attempt may find the worker less loaded), like any other, unknown or
missing cause (an older server)."""


class AssetLoadError(Exception):
    """The asset file cannot be turned into one asset function. Not retryable."""


class TrainingSetRefused(InputError):
    """A training set's read gave a result the function cannot get. Not retryable."""


class ScoringSetRefused(InputError):
    """A scoring set's read gave a column twice: every attempt repeats it. Not retryable."""


class OutcomeSetRefused(InputError):
    """An outcome set's read gave a column twice: every attempt repeats it. Not retryable."""


class ModelRefused(InputError):
    """A model input this task may not, or cannot, load: every attempt repeats it."""


class UploadRefused(Exception):
    """The server refused the upload as invalid. Not retryable: the same bytes fail again."""


class TrackingIncomplete(Exception):
    """A model version is stored, but its params and metrics are not rows of their tables yet.

    Retryable: another attempt stores another version, whose rows the server writes again.
    """


NOT_TRACKED = (
    "version {version} of {table} is stored, but the server could not write its params and "
    "metrics to the tables {table}__params and {table}__metrics, also when asked again; another "
    "attempt stores a new version. The server's log says why"
)


_PERMANENT_REFUSALS = (PermissionDenied, NotFound, AuthenticationError, PayloadTooLarge)
"""SDK errors that repeat on every attempt. A 413 is the operator's size limit (a manifest of
too many files, an append over its cap): the same request is refused again."""
_STORED_MANIFEST_REFUSALS = (StoredManifestInvalid, StoredManifestDamaged)
"""Why the SDK refused to download a version whose stored manifest is damaged or over a limit
it enforces: the same manifest comes back on every attempt. A downloaded *file* that does not
match (a plain `ArtifactCorrupt`) may be transient and is not listed."""

PHASES = ("load", "inputs", "function", "validate", "upload")
_USER_CODE_PHASES = ("load", "function")
"""Phases in which the repository's code runs: the message names the exception's type."""


def _retryable(phase: str, cause: BaseException) -> bool:
    """Decide whether another attempt could end differently.

    Parameters
    ----------
    phase
        Where the failure came from.
    cause
        The exception.

    Returns
    -------
    bool
        `False` for a failure that repeats: an invalid result, a file that is
        not one asset or does not compile, a missing module, a model input that may not or cannot
        be loaded (`ModelRefused`), a refused request, an
        input query the server says failed for good (`_PERMANENT_QUERY_CAUSES`), an artifact
        whose stored manifest the client rejects (`_STORED_MANIFEST_REFUSALS`), a 413 (the
        operator's size limit).
        A `TypeError` (or a subclass) raised out of the asset's function is a mistake in
        its code that every attempt repeats; an error of `lakana.ingest` says itself whether
        another attempt could help (`IngestError.retryable`: a connection the asset does not
        declare, or the server refused, repeats); no other exception type of the function is
        judged by its class. A 404 on the download of an artifact input is the exception
        among refused requests: the version may have been pruned since the worker resolved it, so
        another attempt, which resolves again, can end differently (the retries are
        bounded, and the worker fails an input with no live version for good).
    """
    origin = cause.__cause__ if isinstance(cause, InputError) else cause
    if isinstance(cause, TaskStopped):
        # A stop the worker did not ask for (an operator, a service manager) leaves the record
        # to decide; the worker's own stop decides by itself.
        return True
    if phase == "function" and isinstance(cause, IngestError) and cause.retryable is not None:
        return cause.retryable
    if isinstance(origin, MemoryError) or (phase == "function" and isinstance(cause, TypeError)):
        return False
    permanent = (
        InvalidResult,
        AssetLoadError,
        UploadRefused,
        WorkspaceError,
        TrainingSetRefused,
        ScoringSetRefused,
        OutcomeSetRefused,
        ModelRefused,
    )
    if isinstance(cause, permanent) or phase == "validate":
        return False
    if (
        phase == "inputs"
        and isinstance(origin, QueryFailed)
        and origin.cause in _PERMANENT_QUERY_CAUSES
    ):
        return False
    if phase == "inputs" and isinstance(origin, _STORED_MANIFEST_REFUSALS):
        return False
    if phase == "load":
        return not isinstance(cause, (SyntaxError, ModuleNotFoundError))
    if phase == "inputs" and isinstance(cause, ArtifactInputError) and isinstance(origin, NotFound):
        return True
    return not (phase in ("inputs", "upload") and isinstance(origin, _PERMANENT_REFUSALS))


class Failure(Exception):
    """A failure of one phase of the run; carries the original exception.

    Parameters
    ----------
    phase
        One of `PHASES`.
    cause
        What was raised, including `BaseException` subclasses such as
        `KeyboardInterrupt` that user code can raise.
    """

    def __init__(self, phase: str, cause: BaseException) -> None:
        super().__init__(phase)
        self.phase = phase
        self.cause = cause


class _Phase:
    """Context manager that wraps whatever its block raises in a `Failure`.

    Parameters
    ----------
    name
        One of `PHASES`.
    """

    def __init__(self, name: str) -> None:
        self.name = name

    def __enter__(self) -> None:
        """Enter the phase."""

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback_: types.TracebackType | None,
    ) -> None:
        """Wrap an exception from the block.

        Parameters
        ----------
        exc_type
            The exception's class, if any.
        exc
            The exception, if any.
        traceback_
            Its traceback.

        Raises
        ------
        Failure
            For any exception that is not already one.
        """
        if exc is not None and not isinstance(exc, Failure):
            raise Failure(self.name, exc) from exc


class _Batches:
    """What a batched input's parameter gets: its parts, one DataFrame at a time, read once.

    Parameters
    ----------
    parameter
        The input's parameter, for the message of a second loop.
    frames
        Fetches and converts each part when asked for it.
    """

    def __init__(self, parameter: str, frames: Iterator[pl.DataFrame]) -> None:
        self._parameter = parameter
        self._frames = frames
        self._read = False
        self.failed: InputError | None = None
        """The error fetching a part raised, so the harness reports it at phase ``inputs``."""

    def __iter__(self) -> Iterator[pl.DataFrame]:
        """Start the one loop over the parts.

        Returns
        -------
        Iterator
            One DataFrame per part, each fetched only when the loop asks for it.

        Raises
        ------
        TypeError
            On a second loop (`BATCHES_READ_ONCE`).
        """
        if self._read:
            raise TypeError(BATCHES_READ_ONCE.format(parameter=self._parameter))
        self._read = True
        return self._each()

    def _each(self) -> Iterator[pl.DataFrame]:
        """Hand out the parts, remembering a failure to fetch one.

        Yields
        ------
        pl.DataFrame
            The next part.

        Raises
        ------
        InputError
            If a part cannot be fetched or converted.
        """
        while True:
            try:
                frame = next(self._frames)
            except StopIteration:
                return
            except InputError as exc:
                self.failed = exc
                raise
            yield frame


class _UserCode(_Phase):
    """Phase ``function``, except that a batched input's own failure is phase ``inputs``.

    Parameters
    ----------
    values
        The function's arguments; each `_Batches` among them says what it raised. Read when the
        block ends, so a dict filled inside it (`_scored_batches`' current call) counts.
    """

    def __init__(self, values: dict[str, object]) -> None:
        super().__init__("function")
        self._values = values

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback_: types.TracebackType | None,
    ) -> None:
        """Wrap an exception from the block.

        Parameters
        ----------
        exc_type
            The exception's class, if any.
        exc
            The exception, if any.
        traceback_
            Its traceback.

        Raises
        ------
        Failure
            Of phase ``inputs`` for the error a batched input raised while fetching a part, of
            phase ``function`` for anything else.
        """
        batches = [value for value in self._values.values() if isinstance(value, _Batches)]
        if exc is not None and any(each.failed is exc for each in batches):
            raise Failure("inputs", exc) from exc
        super().__exit__(exc_type, exc, traceback_)


@dataclass(frozen=True)
class FeatureColumns:
    """One feature table of a model task's training set, as the worker read it.

    Parameters
    ----------
    table
        Its dotted name.
    key
        Its entity key columns.
    time
        Its event-time column; `None` for a table that keeps history.
    columns
        The columns the read takes from it, in order.
    """

    table: str
    key: tuple[str, ...]
    time: str | None
    columns: tuple[str, ...]


@dataclass(frozen=True)
class TrainingSetRead:
    """One training set's point-in-time read, as the worker built it.

    Parameters
    ----------
    sql
        The read query, run through the query API with the task's token.
    tables
        Every table it reads (the spine and each feature table), as the worker sent them.
    spine
        The spine's dotted name; only a version 7 document sends it.
    time
        The spine's time column; only a version 7 document sends it.
    features
        Each feature table with the columns the read takes; only a version 7 document sends
        them.
    """

    sql: str
    tables: tuple[str, ...]
    spine: str | None = None
    time: str | None = None
    features: tuple[FeatureColumns, ...] = ()


@dataclass(frozen=True)
class ScoringSetRead:
    """One scoring set's point-in-time read, as the worker built it for the model version loaded.

    Parameters
    ----------
    sql
        The read query, run through the query API with the task's token.
    tables
        Every table it reads (the spine and the version's feature tables).
    model
        The parameter of the model input whose features it joins.
    columns
        The version's feature columns, in its order: what the function receives after the
        spine's columns.
    """

    sql: str
    tables: tuple[str, ...]
    model: str
    columns: tuple[str, ...]
    versions: dict[int, ScoringSetRead] = field(default_factory=dict)
    """The read of each version the model input's pointers name, when it names pointers."""


@dataclass(frozen=True)
class OutcomeSetRead:
    """One outcome set's read, as the worker built it for the run's time.

    Parameters
    ----------
    sql
        The read query, run through the query API with the task's token.
    tables
        The spine and the outcome table.
    """

    sql: str
    tables: tuple[str, ...]


@dataclass(frozen=True)
class PointedVersion:
    """One version a model input's pointer named when the run was created.

    Parameters
    ----------
    pointer
        The pointer's name.
    version
        The version.
    act
        Whether its rows are acted on.
    """

    pointer: str
    version: int
    act: bool


@dataclass(frozen=True)
class PredictionsRead:
    """The columns Lakana adds to a scoring asset's rows.

    Parameters
    ----------
    model
        The parameter of the model input the rows come from.
    columns
        ``version``, ``pointer``, ``act`` and ``scored_at`` to its column, for each kept.
    scored_at
        The run's time, which every row gets.
    """

    model: str
    columns: dict[str, str]
    scored_at: dt.datetime


@dataclass(frozen=True)
class SplitRead:
    """The A/B test a split model input takes part in, as the worker resolved it.

    Parameters
    ----------
    test
        The test's name.
    salt_model
        The model's dotted name, lower case: with `test`, the assignment's salt.
    arms
        Each arm's pointer → its share in basis points; each a pointer the input scores.
    key
        The key columns of the rows the function returns, which the hash reads.
    default
        The arm of every entity no arm holds: the input's acted-on pointer.
    """

    test: str
    salt_model: str
    arms: dict[str, int]
    key: tuple[str, ...]
    default: str


@dataclass(frozen=True)
class TaskDescription:
    """What the worker tells the harness on stdin.

    Parameters
    ----------
    server_url
        Base URL of the Lakana server.
    token
        The task's bound token. Left out of `repr`.
    environment
        The environment to read from and write to.
    asset_path
        The asset file, relative to the working directory.
    table
        The asset's own dotted table name.
    inputs
        Parameter name → dotted table name.
    expected_snapshot_id
        The target's snapshot id as the worker read it, or ``"none"``.
    result_path
        Where to write the result record.
    request_timeout_seconds
        Bound of every HTTP request and of each input query's wait.
    parent_pid
        The worker's pid, when it sent one. A harness whose parent is not this
        process exits at once: the worker died before the kernel could be asked
        to kill the harness with it.
    output
        ``table`` (the function returns a DataFrame), ``artifact`` (it writes
        into `lakana.output_dir()` and returns a path inside it) or ``model`` (it returns a
        `lakana.Model`; only a version 7 document).
    input_kinds
        Parameter name → ``table``, ``artifact`` or ``model`` (only a version 7 document); every
        input has an entry.
    input_versions
        Parameter name → the artifact or model version the worker resolved; exactly the
        artifact and model inputs.
    work_dir
        The attempt's private directory: ``inputs`` and ``output`` are created
        in it.
    decimals
        ``float`` or ``exact`` from the deployed manifest, or `None` when the
        worker sent none (an older worker): the decorator's own value then applies.
    write
        ``replace``, ``append``, ``merge`` or ``history``; ``replace`` for a version 2 document.
    key
        The key's columns; empty unless `write` is ``merge`` or ``history``.
    watermark_column
        The asset's `watermark` column, if the worker sent one.
    watermark
        The largest value of that column the table held when the worker read it, decoded;
        `None` when there is none yet. What `ctx.watermark()` returns.
    connections
        Each declared connection's name to what the worker sent about it (its ``kind``).
    table_exists
        Whether the table existed when the worker read it: one created by a first run of zero
        rows has no snapshot (`expected_snapshot_id` ``"none"``) and still exists. Version 2
        documents leave it out; then ``"none"`` means a first run.
    evolve_schema
        Whether a replace lets the table take the result's schema (the asset says
        ``evolve_schema=True``). Either version may carry it; an absent key means `False`.
    valid_from
        A history asset's `valid_from` column, or `None`.
    close_missing
        Whether a history asset closes the keys it no longer returns.
    recorded
        The files the target recorded as read within 30 days of its watermark, from the
        worker's ``files_read_path``; `None` when the worker sent none.
    record_horizon
        The horizon of a record the worker loaded only in part: every file at or before it
        counts as read. `None` otherwise.
    recorded_connections
        The connections with any file in the record's window, from the worker; `None` when it
        sent none.
    training_sets
        Each training set's parameter to its read; only a version 5, 6 or 7 document has any.
    batched
        The input (or training set) read in batches to the rows of one batch; only a version 6
        document has one.
    yields
        Whether the function yields its result in batches; only a version 6 document says so.
    skops_trusted
        The types skops may load beyond its defaults (the project's `models.skops_trusted`);
        only a version 7 document has any.
    scoring_sets
        Each scoring set's parameter to its read; only a version 7 document has any.
    load_pickle
        The model inputs the project lets the task load when a version is stored with pickle
        (`models.load_pickle`); only a version 7 document has any.
    models
        Each model input that names pointers to the versions they named, the acted-on one
        first; only a version 7 document has any.
    predictions
        The columns Lakana adds to the rows; only a version 7 document has them.
    split
        The model input the rows come from to the A/B test it splits by; only a version 7
        document has one, and only while a test stood when the run was created.
    outcome_sets
        Each outcome set's parameter to its read; only a version 7 document has any.
    run
        What `ctx.run` gives; `None` when the worker sent none.
    """

    server_url: str
    token: str = field(repr=False)
    environment: str
    asset_path: str
    table: str
    inputs: dict[str, str]
    expected_snapshot_id: int | str
    result_path: str
    request_timeout_seconds: float
    parent_pid: int | None = None
    output: str = "table"
    input_kinds: dict[str, str] = field(default_factory=dict)
    input_versions: dict[str, int] = field(default_factory=dict)
    work_dir: str = ""
    decimals: str | None = None
    write: str = "replace"
    key: tuple[str, ...] = ()
    watermark_column: str | None = None
    watermark: WatermarkValue | None = None
    connections: dict[str, dict[str, object]] = field(default_factory=dict)
    table_exists: bool = False
    evolve_schema: bool = False
    valid_from: str | None = None
    close_missing: bool = False
    recorded: frozenset[ReadFile] | None = None
    record_horizon: dt.datetime | None = None
    recorded_connections: frozenset[str] | None = None
    training_sets: dict[str, TrainingSetRead] = field(default_factory=dict)
    batched: dict[str, int] = field(default_factory=dict)
    yields: bool = False
    skops_trusted: tuple[str, ...] = ()
    scoring_sets: dict[str, ScoringSetRead] = field(default_factory=dict)
    load_pickle: tuple[str, ...] = ()
    models: dict[str, tuple[PointedVersion, ...]] = field(default_factory=dict)
    predictions: PredictionsRead | None = None
    split: dict[str, SplitRead] = field(default_factory=dict)
    outcome_sets: dict[str, OutcomeSetRead] = field(default_factory=dict)
    run: RunInfo | None = None


def _run_info(document: dict[str, object], environment: str, table: str) -> RunInfo | None:
    """Read ``run``: what the asset may know of its own run.

    Parameters
    ----------
    document
        The decoded description; any version may carry the key.
    environment
        The description's environment.
    table
        The asset's table.

    Returns
    -------
    RunInfo or None
        The run; `None` when the worker sent none.

    Raises
    ------
    ValueError
        For a value of another shape.
    """
    value = document.get("run")
    if value is None:
        return None
    bad = ValueError("task description: run is malformed")
    if not isinstance(value, dict):
        raise bad
    attempt, scheduled = value.get("attempt"), value.get("scheduled_for")
    run_id, commit, started = (value.get(k) for k in ("id", "commit", "started_at"))
    if (
        not isinstance(run_id, str)
        or not isinstance(commit, str)
        or not isinstance(started, str)
        or not (scheduled is None or isinstance(scheduled, str))
        or not isinstance(attempt, int)
        or isinstance(attempt, bool)
        or attempt < 1
    ):
        raise bad
    try:
        started_at = dt.datetime.fromisoformat(started)
        scheduled_for = None if scheduled is None else dt.datetime.fromisoformat(scheduled)
    except ValueError:
        raise bad from None
    if started_at.tzinfo is None or (scheduled_for is not None and scheduled_for.tzinfo is None):
        raise bad
    return RunInfo(
        id=run_id,
        commit=commit,
        environment=environment,
        asset=table,
        started_at=started_at.astimezone(dt.UTC),
        scheduled_for=None if scheduled_for is None else scheduled_for.astimezone(dt.UTC),
        attempt=attempt,
    )


def _text(document: dict[str, object], key: str) -> str:
    """Read a non-empty string field.

    Parameters
    ----------
    document
        The decoded description.
    key
        The field.

    Returns
    -------
    str
        The value.

    Raises
    ------
    ValueError
        If the field is missing, not a string, or empty.
    """
    value = document.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"task description: {key} must be a non-empty string")
    return value


def _input_fields(
    document: dict[str, object], inputs: dict[str, str]
) -> tuple[dict[str, str], dict[str, int]]:
    """Check ``input_kinds`` and ``input_versions`` against the inputs.

    Parameters
    ----------
    document
        The decoded description.
    inputs
        Parameter name → dotted object name.

    Returns
    -------
    tuple
        The kinds and the versions.

    Raises
    ------
    ValueError
        If a kind or version is missing, unknown or out of range (``model`` outside a version 7
        document), an artifact or model parameter cannot be a directory name, or two parameters
        that read one object disagree about it.
    """
    kinds = document.get("input_kinds")
    allowed = _KINDS if document.get("version") == MODEL_DESCRIPTION_VERSION else _KINDS[:2]
    if (
        not isinstance(kinds, dict)
        or set(kinds) != set(inputs)
        or not all(isinstance(kind, str) and kind in allowed for kind in kinds.values())
    ):
        raise ValueError(
            "task description: input_kinds must map each input to 'table' or 'artifact' "
            "('model' in a version 7 document)"
        )
    versions = document.get("input_versions")
    artifacts = {parameter for parameter, kind in kinds.items() if kind in ("artifact", "model")}
    if (
        not isinstance(versions, dict)
        or set(versions) != artifacts
        or not all(
            type(version) is int and 1 <= version <= MAX_INPUT_VERSION
            for version in versions.values()
        )
    ):
        raise ValueError(
            "task description: input_versions must give a version for each artifact and model input"
        )
    if not all(_PARAMETER.fullmatch(parameter) for parameter in artifacts):
        raise ValueError(
            "task description: an artifact input's parameter name must be an ASCII identifier "
            "of at most 128 characters (letters, digits and underscores), because the copy of "
            "the artifact is stored in a directory of that name"
        )
    if len({parameter.lower() for parameter in artifacts}) != len(artifacts):
        raise ValueError(
            "task description: two artifact inputs have parameter names that differ only in "
            "case; rename one, as a file system may treat them as one directory"
        )
    seen: dict[str, tuple[str, int | None]] = {}
    for parameter, name in inputs.items():
        this = (kinds[parameter], versions.get(parameter))
        if seen.setdefault(name, this) != this:
            raise ValueError(
                "task description: parameters that read the same object must agree on its kind "
                "and version"
            )
    return dict(kinds), dict(versions)


def _result_path(document: dict[str, object]) -> str:
    """Check where the result record goes.

    Parameters
    ----------
    document
        The decoded description.

    Returns
    -------
    str
        The path.

    Raises
    ------
    ValueError
        Unless it is a non-empty absolute path: the harness changes its working
        directory while it uploads, and a relative path would then mean another file.
    """
    value = _text(document, "result_path")
    if not os.path.isabs(value):
        raise ValueError("task description: result_path must be an absolute path")
    return value


def _work_dir(document: dict[str, object]) -> str:
    """Check that the attempt's directory is one this harness may trust.

    Parameters
    ----------
    document
        The decoded description.

    Returns
    -------
    str
        The path.

    Raises
    ------
    ValueError
        Unless it is an absolute path to a directory (not a link) that is owned
        by the user running the harness and not accessible to group or others.
    """
    value = _text(document, "work_dir")
    if not os.path.isabs(value):
        raise ValueError("task description: work_dir must be an absolute path")
    try:
        info = os.lstat(value)
    except (OSError, ValueError) as exc:
        raise ValueError(
            "task description: work_dir must be an existing directory (not a link)"
        ) from exc
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("task description: work_dir must be an existing directory (not a link)")
    if info.st_uid != os.geteuid():
        raise ValueError("task description: work_dir must be owned by the user running the harness")
    if info.st_mode & 0o077:
        raise ValueError(
            "task description: work_dir must not be accessible to group or others (mode 0700)"
        )
    return value


@dataclass(frozen=True)
class _Writes:
    """How the asset writes its table, from a version 3 or 4 document.

    Parameters
    ----------
    write
        ``replace``, ``append``, ``merge`` or ``history``.
    key
        The key's columns, of a merge or a history write.
    watermark_column
        The watermark column, if any.
    watermark
        Its decoded value, if any.
    connections
        Each declared connection's routing.
    table_exists
        Whether the asset's table existed when the worker read it.
    valid_from
        A history asset's `valid_from` column, or `None`.
    close_missing
        Whether a history asset closes the keys it no longer returns.
    recorded
        The files the target recorded as read, from ``files_read_path``; `None` without one.
    record_horizon
        The record's horizon, if the worker set one.
    recorded_connections
        The connections with any file in the record's window, if the worker sent them.
    """

    write: str = "replace"
    key: tuple[str, ...] = ()
    watermark_column: str | None = None
    watermark: WatermarkValue | None = None
    connections: dict[str, dict[str, object]] = field(default_factory=dict)
    table_exists: bool = False
    valid_from: str | None = None
    close_missing: bool = False
    recorded: frozenset[ReadFile] | None = None
    record_horizon: dt.datetime | None = None
    recorded_connections: frozenset[str] | None = None


_RECORD_ENTRY_BYTES = (MAX_NAME_LENGTH + MAX_ETAG + 63) * 6 + 256
"""The most bytes one file of the worker's record takes: every character of its connection (at
most 63), name and ETag escaped as ``\\u00XX``, and the fixed fields."""
_RECORD_MAX_BYTES = MAX_FILES_READ * _RECORD_ENTRY_BYTES + 1024
_RECORD_REFUSED = "task description: files_read_path must name the worker's record of files read"
_RECORD_TOO_LARGE = (
    "task description: the worker's record of files read (files_read_path) is larger than "
    f"{_RECORD_MAX_BYTES} bytes, more than {MAX_FILES_READ} files can take; the worker and the "
    "task image's lakana do not match: upgrade the worker"
)


def _recorded_files(
    path: object,
) -> tuple[frozenset[ReadFile], dt.datetime | None, frozenset[str] | None]:
    """Read the worker's record of the files the target has read (`files-read.json`).

    Parameters
    ----------
    path
        The description's ``files_read_path``.

    Returns
    -------
    tuple
        The files; the horizon the worker set when it loaded only the newest of them (`None`
        otherwise); and the connections with any file in the window (`None` from a worker
        that does not send them).

    Raises
    ------
    ValueError
        If the path is not absolute, the file is missing or not the record's JSON, or lists
        more than `MAX_FILES_READ` files; or, with its own message, if it is larger than any
        record can be. The message names the field and never a value.
    """
    try:
        if not isinstance(path, str) or not os.path.isabs(path):
            raise ValueError
        with open(path, "rb") as source:
            data = source.read(_RECORD_MAX_BYTES + 1)
    except (OSError, ValueError):
        raise ValueError(_RECORD_REFUSED) from None
    if len(data) > _RECORD_MAX_BYTES:
        raise ValueError(_RECORD_TOO_LARGE)
    try:
        document = json.loads(data)
        files = document.get("files")
        stamp = document.get("horizon")
        horizon = None if stamp is None else dt.datetime.fromisoformat(stamp)
        named = document.get("connections")
        if (
            not isinstance(files, list)
            or len(files) > MAX_FILES_READ
            or (horizon is not None and horizon.tzinfo is None)
            or not (
                named is None
                or (isinstance(named, list) and all(isinstance(c, str) for c in named))
            )
        ):
            raise ValueError
        connections = None if named is None else frozenset(named)
        return frozenset(ReadFile.from_json(item) for item in files), horizon, connections
    except (ValueError, AttributeError, TypeError):
        raise ValueError(_RECORD_REFUSED) from None


def _write_fields(document: dict[str, object]) -> _Writes:
    """Check the fields version 3 adds, and the ``history`` object of version 4.

    Parameters
    ----------
    document
        The decoded description.

    Returns
    -------
    _Writes
        The write mode, key, watermark, connections and a history write's options.

    Raises
    ------
    ValueError
        If a field is missing or has the wrong type, the key is not given exactly for a
        merge or a history write, the watermark's value is not one the worker encodes, or a
        history object is missing or malformed for a history write, or present for another.
        The message names the field and never contains a value.
    """
    write = document.get("write")
    if not isinstance(write, str) or write not in WRITE_CHOICES:
        raise ValueError(
            "task description: write must be 'replace', 'append', 'merge' or 'history'"
        )
    key = document.get("key")
    if (
        not isinstance(key, list)
        or not all(isinstance(column, str) and column and not _unsafe(column) for column in key)
        or bool(key) != (write in ("merge", "history"))
    ):
        raise ValueError(
            "task description: key must name the columns of a merge or a history write, and "
            "only of those"
        )
    watermark = document.get("watermark")
    column: str | None = None
    value: WatermarkValue | None = None
    if watermark is not None:
        named = watermark.get("column") if isinstance(watermark, dict) else None
        raw = watermark.get("value") if isinstance(watermark, dict) else None
        try:
            if (
                not isinstance(named, str)
                or not named
                or _unsafe(named)
                or not isinstance(raw, (str, type(None)))
            ):
                raise ValueError
            column, value = named, None if raw is None else decode_watermark(raw)
        except ValueError:
            raise ValueError(
                "task description: watermark must be null or an object with a column name and "
                "an encoded value (or null)"
            ) from None
    connections = document.get("connections")
    if not isinstance(connections, dict) or not all(
        isinstance(name, str)
        and isinstance(routing, dict)
        and isinstance(routing.get("kind"), str)
        and routing["kind"]
        for name, routing in connections.items()
    ):
        raise ValueError(
            "task description: connections must map each declared connection to an object "
            "with its kind"
        )
    table_exists = document.get("table_exists")
    if not isinstance(table_exists, bool):
        raise ValueError("task description: table_exists must be true or false")
    history = document.get("history")
    valid_from: str | None = None
    close_missing = False
    if write == "history":
        named = history.get("valid_from") if isinstance(history, dict) else None
        closing = history.get("close_missing") if isinstance(history, dict) else None
        if (
            not isinstance(history, dict)
            or not isinstance(closing, bool)
            or not (named is None or (isinstance(named, str) and named and not _unsafe(named)))
        ):
            raise ValueError(
                "task description: history must be an object with valid_from (a column name or "
                "null) and close_missing (true or false)"
            )
        valid_from, close_missing = named, closing
    elif history is not None:
        raise ValueError("task description: history is for a history write only")
    raw_path = document.get("files_read_path")
    recorded: frozenset[ReadFile] | None = None
    horizon: dt.datetime | None = None
    with_files: frozenset[str] | None = None
    if raw_path is not None:
        recorded, horizon, with_files = _recorded_files(raw_path)
    return _Writes(
        recorded=recorded,
        record_horizon=horizon,
        recorded_connections=with_files,
        table_exists=table_exists,
        write=write,
        key=tuple(key),
        watermark_column=column,
        watermark=value,
        connections={name: dict(routing) for name, routing in connections.items()},
        valid_from=valid_from,
        close_missing=close_missing,
    )


def _training_sets(
    document: dict[str, object], inputs: dict[str, str]
) -> dict[str, TrainingSetRead]:
    """Check the ``training_sets`` of a version 5, 6 or 7 document.

    Parameters
    ----------
    document
        The decoded description.
    inputs
        Its plain inputs.

    Returns
    -------
    dict
        Each training set's parameter to its read.

    Raises
    ------
    ValueError
        If the document is version 5, or version 6 with the key, and ``training_sets`` is not a
        non-empty object mapping identifiers to ``{"sql": str, "tables": [str, ...]}`` (every
        string non-empty, at least one table), or a parameter is also an input; or another
        version carries the key. The message never contains a value.
    """
    if document["version"] not in (5, 6, 7):
        if "training_sets" in document:
            raise ValueError(
                "task description: training_sets is for a version 5, 6 or 7 document only"
            )
        return {}
    if document["version"] in (6, 7) and "training_sets" not in document:
        return {}
    raw = document.get("training_sets")
    if not isinstance(raw, dict) or not raw:
        raise ValueError(_TRAINING_SETS_SHAPE)
    reads: dict[str, TrainingSetRead] = {}
    for parameter, read in raw.items():
        sql = read.get("sql") if isinstance(read, dict) else None
        tables = read.get("tables") if isinstance(read, dict) else None
        if (
            not isinstance(parameter, str)
            or not parameter.isidentifier()
            or not isinstance(sql, str)
            or not sql
            or not isinstance(tables, list)
            or not tables
            or not all(isinstance(table, str) and table for table in tables)
        ):
            raise ValueError(_TRAINING_SETS_SHAPE)
        if parameter in inputs:
            raise ValueError(
                "task description: a training set's parameter must not also be an input"
            )
        if document["version"] == MODEL_DESCRIPTION_VERSION:
            reads[parameter] = _model_training_set(read, sql, tables)
        else:
            reads[parameter] = TrainingSetRead(sql, tuple(tables))
    return reads


def _texts(value: object, *, empty: bool) -> tuple[str, ...] | None:
    """Read a list of non-empty strings.

    Parameters
    ----------
    value
        The value; of any type.
    empty
        Whether an empty list is allowed.

    Returns
    -------
    tuple of str or None
        The strings; `None` unless `value` is such a list.
    """
    if not isinstance(value, list) or (not value and not empty):
        return None
    if not all(isinstance(item, str) and item for item in value):
        return None
    return tuple(value)


def _model_training_set(read: dict[str, object], sql: str, tables: list[str]) -> TrainingSetRead:
    """Read a version 7 training set: its read, its spine and time, and its feature columns.

    Parameters
    ----------
    read
        The training set's object.
    sql
        Its read query, already checked.
    tables
        The tables it reads, already checked.

    Returns
    -------
    TrainingSetRead
        The read with `spine`, `time` and `features`.

    Raises
    ------
    ValueError
        `_MODEL_TRAINING_SET_SHAPE` unless the spine and the time are non-empty strings and
        each feature is an object of a table, a non-empty key, a time or null, and its columns.
    """
    spine, time, raw = read.get("spine"), read.get("time"), read.get("features")
    if not isinstance(spine, str) or not spine or not isinstance(time, str) or not time:
        raise ValueError(_MODEL_TRAINING_SET_SHAPE)
    if not isinstance(raw, list):
        raise ValueError(_MODEL_TRAINING_SET_SHAPE)
    features: list[FeatureColumns] = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"table", "key", "time", "columns"}:
            raise ValueError(_MODEL_TRAINING_SET_SHAPE)
        table, key, at = item["table"], _texts(item["key"], empty=False), item["time"]
        columns = _texts(item["columns"], empty=False)
        if (
            not isinstance(table, str)
            or not table
            or key is None
            or columns is None
            or not (at is None or (isinstance(at, str) and at))
        ):
            raise ValueError(_MODEL_TRAINING_SET_SHAPE)
        features.append(FeatureColumns(table, key, at, columns))
    return TrainingSetRead(sql, tuple(tables), spine, time, tuple(features))


def _skops_trusted(document: dict[str, object]) -> tuple[str, ...]:
    """Read the ``skops_trusted`` of a version 7 document.

    Parameters
    ----------
    document
        The decoded description.

    Returns
    -------
    tuple of str
        The type names skops may load beyond its defaults; empty for another version.

    Raises
    ------
    ValueError
        If a version 7 document lacks it or it is not a list of non-empty strings, or another
        version carries it. The message never contains a value.
    """
    if document["version"] != MODEL_DESCRIPTION_VERSION:
        if "skops_trusted" in document:
            raise ValueError("task description: skops_trusted is for a version 7 document only")
        return ()
    trusted = _texts(document.get("skops_trusted"), empty=True)
    if trusted is None:
        raise ValueError("task description: skops_trusted must be a list of type names")
    return trusted


def _load_pickle(document: dict[str, object]) -> tuple[str, ...]:
    """Read the ``load_pickle`` of a version 7 document.

    Parameters
    ----------
    document
        The decoded description.

    Returns
    -------
    tuple of str
        The model names the task may load when stored with pickle; empty for another version.

    Raises
    ------
    ValueError
        If a version 7 document lacks it or it is not a list of non-empty strings, or another
        version carries it. The message never contains a value.
    """
    if document["version"] != MODEL_DESCRIPTION_VERSION:
        if "load_pickle" in document:
            raise ValueError("task description: load_pickle is for a version 7 document only")
        return ()
    names = _texts(document.get("load_pickle"), empty=True)
    if names is None:
        raise ValueError("task description: load_pickle must be a list of model names")
    return names


_SCORING_SETS_SHAPE = (
    "task description: scoring_sets must map each scoring set's parameter to "
    '{"sql": str, "tables": [str, ...], "model": <a model input>, "columns": [str, ...]}'
)


def _scoring_sets(
    document: dict[str, object],
    kinds: dict[str, str],
    training_sets: dict[str, TrainingSetRead],
) -> dict[str, ScoringSetRead]:
    """Read the ``scoring_sets`` of a version 7 document.

    Parameters
    ----------
    document
        The decoded description.
    kinds
        Each input's kind.
    training_sets
        Its training sets.

    Returns
    -------
    dict
        Each scoring set's parameter to its read; empty for another version.

    Raises
    ------
    ValueError
        If a version 7 document lacks it, or it is not an object of identifiers (none an input
        or a training set) to ``{"sql", "tables", "model", "columns"}`` with a non-empty SQL, at
        least one table and one column, and a model that is a model input; or another version
        carries it. The message never contains a value.
    """
    if document["version"] != MODEL_DESCRIPTION_VERSION:
        if "scoring_sets" in document:
            raise ValueError("task description: scoring_sets is for a version 7 document only")
        return {}
    raw = document.get("scoring_sets")
    if not isinstance(raw, dict):
        raise ValueError(_SCORING_SETS_SHAPE)
    reads: dict[str, ScoringSetRead] = {}
    for parameter, read in raw.items():
        if not isinstance(read, dict) or set(read) - {"versions"} != {
            "sql",
            "tables",
            "model",
            "columns",
        }:
            raise ValueError(_SCORING_SETS_SHAPE)
        sql, model = read["sql"], read["model"]
        tables = _texts(read["tables"], empty=False)
        columns = _texts(read["columns"], empty=False)
        if (
            not isinstance(parameter, str)
            or not parameter.isidentifier()
            or parameter in kinds
            or parameter in training_sets
            or not isinstance(sql, str)
            or not sql
            or tables is None
            or columns is None
            or kinds.get(model) != "model"
        ):
            raise ValueError(_SCORING_SETS_SHAPE)
        versions = _scoring_set_versions(read.get("versions", {}), cast("str", model))
        reads[parameter] = ScoringSetRead(sql, tables, cast("str", model), columns, versions)
    return reads


_OUTCOME_SETS_SHAPE = (
    "task description: outcome_sets must map each outcome set's parameter to "
    '{"sql": str, "tables": [str, ...]}'
)


def _outcome_sets(document: dict[str, object], taken: Collection[str]) -> dict[str, OutcomeSetRead]:
    """Read the ``outcome_sets`` of a version 7 document.

    Parameters
    ----------
    document
        The decoded description.
    taken
        The parameters of its inputs, training sets and scoring sets.

    Returns
    -------
    dict
        Each outcome set's parameter to its read; empty without the key.

    Raises
    ------
    ValueError
        If it is not an object of identifiers (none in `taken`) to ``{"sql", "tables"}`` with a
        non-empty SQL and at least one table; or another version carries it. The message never
        contains a value.
    """
    if document["version"] != MODEL_DESCRIPTION_VERSION:
        if "outcome_sets" in document:
            raise ValueError("task description: outcome_sets is for a version 7 document only")
        return {}
    if "outcome_sets" not in document:
        return {}
    raw = document["outcome_sets"]
    if not isinstance(raw, dict):
        raise ValueError(_OUTCOME_SETS_SHAPE)
    reads: dict[str, OutcomeSetRead] = {}
    for parameter, read in raw.items():
        if not isinstance(read, dict) or set(read) != {"sql", "tables"}:
            raise ValueError(_OUTCOME_SETS_SHAPE)
        sql, tables = read["sql"], _texts(read["tables"], empty=False)
        if (
            not parameter.isidentifier()
            or parameter in taken
            or not isinstance(sql, str)
            or not sql
            or tables is None
        ):
            raise ValueError(_OUTCOME_SETS_SHAPE)
        reads[parameter] = OutcomeSetRead(sql, tables)
    return reads


_VERSIONS_SHAPE = (
    "task description: a scoring set's versions must map each version's number to "
    '{"sql": str, "tables": [str, ...], "columns": [str, ...]}'
)
_MODELS_SHAPE = (
    "task description: models must map each model input to its pointers, the acted-on one "
    'first: [{"pointer": str, "version": int, "act": bool}, ...]'
)
_PREDICTIONS_SHAPE = (
    'task description: predictions must be {"model": <a model input>, "columns": '
    '{"version" | "pointer" | "act" | "scored_at": str}, "scored_at": <an ISO time with its '
    "zone>}"
)
_PREDICTION_ROLES = frozenset({"version", "pointer", "act", "scored_at", "test", "group"})
_SPLIT_SHAPE = (
    'task description: split must map the predicted model input to {"test": <a test name>, '
    '"salt_model": str, "arms": {<a shadowed pointer>: <basis points from 1 to 5000>, ...}, '
    '"key": [<1 to 4 distinct column names>]}'
)
_TEST_NAME = re.compile(r"\A[a-z][a-z0-9_]{0,62}\Z")
"""A test's name, as `lakana.yaml` accepts it."""
_MAX_ARM_SHARE = 5000
"""The largest share of one arm, in basis points."""
_MAX_KEY_COLUMNS = 4
"""The most key columns a split reads."""


def _scoring_set_versions(raw: object, model: str) -> dict[int, ScoringSetRead]:
    """Read a scoring set's ``versions``.

    Parameters
    ----------
    raw
        The decoded value.
    model
        The scoring set's model input.

    Returns
    -------
    dict
        Each version's number to its read; empty for ``{}``.

    Raises
    ------
    ValueError
        Unless `raw` maps decimal numbers from 1 to 2147483647 to ``{"sql", "tables",
        "columns"}`` with a non-empty SQL and at least one table and one column.
    """
    if not isinstance(raw, dict):
        raise ValueError(_VERSIONS_SHAPE)
    versions: dict[int, ScoringSetRead] = {}
    for number, read in raw.items():
        version = _version_number(number)
        if (
            version is None
            or not isinstance(read, dict)
            or set(read) != {"sql", "tables", "columns"}
        ):
            raise ValueError(_VERSIONS_SHAPE)
        sql = read["sql"]
        tables = _texts(read["tables"], empty=False)
        columns = _texts(read["columns"], empty=False)
        if not isinstance(sql, str) or not sql or tables is None or columns is None:
            raise ValueError(_VERSIONS_SHAPE)
        versions[version] = ScoringSetRead(sql, tables, model, columns)
    return versions


def _version_number(value: object) -> int | None:
    """Read a version's number, as a JSON number or as an object's key.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    int or None
        The number from 1 to 2147483647; `None` for anything else.
    """
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 10:
        value = int(value) if not value.startswith("0") else None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 2**31 - 1:
        return None
    return value


def _models(
    document: dict[str, object], kinds: dict[str, str], versions: dict[str, int]
) -> dict[str, tuple[PointedVersion, ...]]:
    """Read the ``models`` of a version 7 document.

    Parameters
    ----------
    document
        The decoded description.
    kinds
        Each input's kind.
    versions
        Each artifact and model input's version.

    Returns
    -------
    dict
        Each model input that names pointers to their versions; empty without the key.

    Raises
    ------
    ValueError
        If another version carries it, or it does not map model inputs to a list of one acted-on
        pointer (whose version is the input's) and then at most 15 shadows, each a distinct
        pointer name with a version.
    """
    if "models" not in document:
        return {}
    if document["version"] != MODEL_DESCRIPTION_VERSION:
        raise ValueError("task description: models is for a version 7 document only")
    raw = document["models"]
    if not isinstance(raw, dict):
        raise ValueError(_MODELS_SHAPE)
    found: dict[str, tuple[PointedVersion, ...]] = {}
    for parameter, pointed in raw.items():
        if kinds.get(parameter) != "model" or not isinstance(pointed, list):
            raise ValueError(_MODELS_SHAPE)
        if not 1 <= len(pointed) <= MAX_SHADOWS + 1:
            raise ValueError(_MODELS_SHAPE)
        named: list[PointedVersion] = []
        for index, item in enumerate(pointed):
            if not isinstance(item, dict) or set(item) != {"pointer", "version", "act"}:
                raise ValueError(_MODELS_SHAPE)
            pointer, act = item["pointer"], item["act"]
            version = _version_number(item["version"])
            if (
                not isinstance(pointer, str)
                or POINTER_PATTERN.match(pointer) is None
                or pointer in RESERVED_POINTERS
                or act is not (index == 0)
                or version is None
                or isinstance(item["version"], str)
            ):
                raise ValueError(_MODELS_SHAPE)
            named.append(PointedVersion(pointer, version, act))
        if len({item.pointer for item in named}) != len(named):
            raise ValueError(_MODELS_SHAPE)
        if versions.get(parameter) != named[0].version:
            raise ValueError(_MODELS_SHAPE)
        found[parameter] = tuple(named)
    return found


def _check_scoring_versions(
    scoring_sets: dict[str, ScoringSetRead], models: dict[str, tuple[PointedVersion, ...]]
) -> None:
    """Check that a scoring set has a read for each version its model input's pointers name.

    Parameters
    ----------
    scoring_sets
        The scoring sets.
    models
        The pointed model inputs.

    Raises
    ------
    ValueError
        For a scoring set of a pointed model input without a read of one of its versions, or
        with a read of a version none of its pointers names.
    """
    for read in scoring_sets.values():
        pointed = models.get(read.model)
        wanted = set() if pointed is None else {item.version for item in pointed}
        if set(read.versions) != wanted:
            raise ValueError(_VERSIONS_SHAPE)


def _predictions(document: dict[str, object], kinds: dict[str, str]) -> PredictionsRead | None:
    """Read the ``predictions`` of a version 7 document.

    Parameters
    ----------
    document
        The decoded description.
    kinds
        Each input's kind.

    Returns
    -------
    PredictionsRead or None
        The columns; `None` without the key.

    Raises
    ------
    ValueError
        If another version carries it, or it is not a model input, at least one of the four
        roles to distinct column names, and a time with its zone.
    """
    if "predictions" not in document:
        return None
    if document["version"] != MODEL_DESCRIPTION_VERSION:
        raise ValueError("task description: predictions is for a version 7 document only")
    raw = document["predictions"]
    if not isinstance(raw, dict) or set(raw) != {"model", "columns", "scored_at"}:
        raise ValueError(_PREDICTIONS_SHAPE)
    model, columns, scored_at = raw["model"], raw["columns"], raw["scored_at"]
    if not isinstance(model, str) or kinds.get(model) != "model":
        raise ValueError(_PREDICTIONS_SHAPE)
    if (
        not isinstance(columns, dict)
        or not columns
        or not set(columns) <= _PREDICTION_ROLES
        or not all(
            isinstance(name, str) and name and not _unsafe(name) for name in columns.values()
        )
        or len(set(columns.values())) != len(columns)
    ):
        raise ValueError(_PREDICTIONS_SHAPE)
    try:
        at = dt.datetime.fromisoformat(scored_at) if isinstance(scored_at, str) else None
    except ValueError:
        at = None
    if at is None or at.tzinfo is None:
        raise ValueError(_PREDICTIONS_SHAPE)
    return PredictionsRead(model, dict(columns), at.astimezone(dt.UTC))


def _split(
    document: dict[str, object],
    models: dict[str, tuple[PointedVersion, ...]],
    predictions: PredictionsRead | None,
) -> dict[str, SplitRead]:
    """Read the ``split`` of a version 7 document.

    Parameters
    ----------
    document
        The decoded description.
    models
        The pointed model inputs.
    predictions
        Its `predictions`.

    Returns
    -------
    dict
        The predicted model input to its test; empty without the key.

    Raises
    ------
    ValueError
        If another version carries it, or it is not exactly the model input `predictions`
        names, with pointers, to a test name, a non-empty model name, 1 to 16 arms (each a
        pointer the input scores but does not act on, from 1 to 5000 basis points, at most
        10000 in all) and 1 to 4 distinct column names.
    """
    if "split" not in document:
        return {}
    if document["version"] != MODEL_DESCRIPTION_VERSION:
        raise ValueError("task description: split is for a version 7 document only")
    raw = document["split"]
    if (
        not isinstance(raw, dict)
        or predictions is None
        or set(raw) != {predictions.model}
        or predictions.model not in models
    ):
        raise ValueError(_SPLIT_SHAPE)
    parameter = predictions.model
    plan = raw[parameter]
    if not isinstance(plan, dict) or set(plan) != {"test", "salt_model", "arms", "key"}:
        raise ValueError(_SPLIT_SHAPE)
    test, model, arms, key = plan["test"], plan["salt_model"], plan["arms"], plan["key"]
    act, *others = models[parameter]
    scored = {item.pointer for item in others}
    if (
        not isinstance(test, str)
        or _TEST_NAME.match(test) is None
        or not isinstance(model, str)
        or not model
        or not isinstance(arms, dict)
        or not 1 <= len(arms) <= MAX_SHADOWS + 1
        or not all(
            pointer in scored
            and not isinstance(share, bool)
            and isinstance(share, int)
            and 1 <= share <= _MAX_ARM_SHARE
            for pointer, share in arms.items()
        )
        or sum(arms.values()) > _ab.BUCKETS
        or not isinstance(key, list)
        or not 1 <= len(key) <= _MAX_KEY_COLUMNS
        or not all(isinstance(column, str) and column and not _unsafe(column) for column in key)
        or len(set(key)) != len(key)
    ):
        raise ValueError(_SPLIT_SHAPE)
    return {parameter: SplitRead(test, model, dict(arms), tuple(key), act.pointer)}


def _batches(
    document: dict[str, object],
    kinds: dict[str, str],
    training_sets: Collection[str],
    write: str,
) -> tuple[dict[str, int], bool]:
    """Check the ``batched`` and ``yields`` of a version 6 document.

    Parameters
    ----------
    document
        The decoded description.
    kinds
        Each input's kind.
    training_sets
        The parameters of its training sets, scoring sets and outcome sets: any may be read in
        batches.
    write
        Its write mode.

    Returns
    -------
    tuple
        The input read in batches to its rows (empty for none), and whether the function yields.

    Raises
    ------
    ValueError
        If another version carries either key, ``batched`` maps anything but at most one table
        input or training set to an integer from `MIN_BATCH_ROWS` to `MAX_BATCH_ROWS`,
        ``yields`` is not a boolean, or is true for an artifact or a write other than a replace
        or an append. The message never contains a value.
    """
    if document["version"] not in (6, 7):
        if "batched" in document or "yields" in document:
            raise ValueError(
                "task description: batched and yields are for a version 6 or 7 document only"
            )
        return {}, False
    raw = document.get("batched")
    if not isinstance(raw, dict) or len(raw) > 1:
        raise ValueError(_BATCHED_SHAPE)
    for parameter, rows in raw.items():
        if (
            not (kinds.get(parameter) == "table" or parameter in training_sets)
            or isinstance(rows, bool)
            or not isinstance(rows, int)
            or not MIN_BATCH_ROWS <= rows <= MAX_BATCH_ROWS
        ):
            raise ValueError(_BATCHED_SHAPE)
    yields = document.get("yields")
    if not isinstance(yields, bool):
        raise ValueError("task description: yields must be true or false")
    if yields and (write not in ("replace", "append") or document.get("output") != "table"):
        raise ValueError("task description: yields is for a replace or an append of a table")
    return dict(raw), yields


def parse_description(text: str) -> TaskDescription:
    """Parse and check the task description.

    Parameters
    ----------
    text
        The JSON document read from stdin.

    Returns
    -------
    TaskDescription
        The description.

    Raises
    ------
    ValueError
        If the document is not JSON (an integer of thousands of digits and a
        document nested too deeply are not), not version 2, 3, 4, 5, 6 or 7, or a field has the
        wrong type, value or relation to another. The message names the field
        and never contains a value.
    """
    try:
        document = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ValueError("task description: not valid JSON") from exc
    if (
        not isinstance(document, dict)
        or type(document.get("version")) is not int
        or document["version"] not in DESCRIPTION_VERSIONS
    ):
        raise ValueError("task description: expected a version 2, 3, 4, 5, 6 or 7 document")
    inputs = document.get("inputs")
    if not isinstance(inputs, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in inputs.items()
    ):
        raise ValueError("task description: inputs must map parameter names to table names")
    expected = document.get("expected_snapshot_id")
    if isinstance(expected, bool) or not (isinstance(expected, int) or expected == "none"):
        raise ValueError("task description: expected_snapshot_id must be an id or 'none'")
    timeout = document.get("request_timeout_seconds")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("task description: request_timeout_seconds must be a positive number")
    parent = document.get("parent_pid")
    if parent is not None and (
        isinstance(parent, bool) or not isinstance(parent, int) or parent < 1
    ):
        raise ValueError("task description: parent_pid must be a positive integer")
    output = document.get("output")
    if output not in _OUTPUTS or not isinstance(output, str):
        raise ValueError("task description: output must be 'table', 'artifact' or 'model'")
    if output == "model" and document["version"] != MODEL_DESCRIPTION_VERSION:
        raise ValueError("task description: output 'model' comes in a version 7 document only")
    kinds, versions = _input_fields(document, inputs)
    decimals = document.get("decimals")
    if decimals is not None and decimals not in DECIMALS_MODES:
        raise ValueError("task description: decimals must be 'float' or 'exact'")
    # Versions 5 and 6 carry the write keys too: a merge or a history asset with a training set
    # must never run as a replace.
    writes = _write_fields(document) if document["version"] in (3, 4, 5, 6, 7) else _Writes()
    training_sets = _training_sets(document, inputs)
    scoring_sets = _scoring_sets(document, kinds, training_sets)
    models = _models(document, kinds, versions)
    _check_scoring_versions(scoring_sets, models)
    predictions = _predictions(document, kinds)
    outcome_sets = _outcome_sets(document, {*inputs, *training_sets, *scoring_sets})
    batched, yields = _batches(
        document, kinds, {*training_sets, *scoring_sets, *outcome_sets}, writes.write
    )
    evolve_schema = document.get("evolve_schema", False)
    if not isinstance(evolve_schema, bool):
        raise ValueError("task description: evolve_schema must be true or false")
    return TaskDescription(
        server_url=_text(document, "server_url"),
        token=_text(document, "token"),
        environment=_text(document, "environment"),
        asset_path=_text(document, "asset_path"),
        table=_text(document, "table"),
        inputs=dict(inputs),
        expected_snapshot_id=expected,
        result_path=_result_path(document),
        request_timeout_seconds=float(timeout),
        parent_pid=parent,
        output=output,
        input_kinds=kinds,
        input_versions=versions,
        work_dir=_work_dir(document),
        decimals=decimals,
        write=writes.write,
        key=writes.key,
        watermark_column=writes.watermark_column,
        watermark=writes.watermark,
        connections=writes.connections,
        table_exists=writes.table_exists,
        evolve_schema=evolve_schema,
        valid_from=writes.valid_from,
        close_missing=writes.close_missing,
        recorded=writes.recorded,
        record_horizon=writes.record_horizon,
        recorded_connections=writes.recorded_connections,
        training_sets=training_sets,
        batched=batched,
        yields=yields,
        skops_trusted=_skops_trusted(document),
        scoring_sets=scoring_sets,
        load_pickle=_load_pickle(document),
        models=models,
        predictions=predictions,
        split=_split(document, models, predictions),
        outcome_sets=outcome_sets,
        run=_run_info(document, _text(document, "environment"), _text(document, "table")),
    )


def _quoted(table: str) -> str:
    """Quote a dotted table name for SQL.

    Parameters
    ----------
    table
        ``namespace.table``; no component contains a dot.

    Returns
    -------
    str
        Each component in double quotes, embedded quotes doubled.
    """
    return ".".join('"' + part.replace('"', '""') + '"' for part in table.split("."))


def _load(root: Path, asset_path: str) -> Callable[..., object]:
    """Import the asset file and return its one asset function.

    The file is loaded by path under a private module name, so a file named
    like an installed package (`assets/gold/polars.py`) shadows nothing.

    Parameters
    ----------
    root
        The unpacked code directory.
    asset_path
        The asset file, relative to `root`.

    Returns
    -------
    callable
        The function carrying an `AssetSpec`.

    Raises
    ------
    AssetLoadError
        If the path leaves `root` or is not a file, the module does not have
        exactly one top-level `def` decorated with `@asset` (the one deploy
        discovery picked; a nested or imported one never counts), that
        function is an ``async def`` (deploy refuses it too), or its name no
        longer refers to that function.
    """
    path = (root / asset_path).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise AssetLoadError(f"{asset_path} is not a file of this repository")
    spec = importlib.util.spec_from_file_location(_MODULE_NAME, path)
    if spec is None or spec.loader is None:  # pragma: no cover -- a .py path always has a loader
        raise AssetLoadError(f"{asset_path} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.modules[_MODULE_NAME] = module
    spec.loader.exec_module(module)
    tree = ast.parse(path.read_bytes())  # bytes: the BOM and CRLF are handled as deploy does
    name_bound, module_bound = _bindings(tree)
    found = [
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(_is_asset(d, name_bound, module_bound) for d in node.decorator_list)
    ]
    if not found:
        raise AssetLoadError(f"{asset_path} has no function decorated with @asset")
    if len(found) > 1:
        raise AssetLoadError(f"{asset_path} has more than one function decorated with @asset")
    node = found[0]
    if len(node.decorator_list) != 1:
        raise AssetLoadError(
            f"{asset_path}: the asset function must have @asset(...) as its only decorator"
        )
    if isinstance(node, ast.AsyncFunctionDef):
        raise AssetLoadError(f"{asset_path}: an asset function must not be async")
    value = getattr(module, node.name, None)
    if (
        not isinstance(value, types.FunctionType)
        or value.__code__.co_firstlineno != node.decorator_list[0].lineno
        or not isinstance(getattr(value, ASSET_ATTRIBUTE, None), AssetSpec)
    ):
        raise AssetLoadError(
            f"{asset_path}: the asset function {node.name!r} was replaced or wrapped after it "
            "was defined; the name must still refer to the function @asset decorated"
        )
    return value


def _bindings(tree: ast.Module) -> tuple[bool, bool]:
    """Find how the module's top level imports the decorator (as deploy does).

    Parameters
    ----------
    tree
        The parsed module.

    Returns
    -------
    tuple of bool
        Whether ``from lakana import asset`` binds `asset`, and whether
        ``import lakana`` binds `lakana`.
    """
    name_bound = module_bound = False
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module == "lakana" and node.level == 0:
            name_bound = name_bound or any(
                alias.name == "asset" and alias.asname in (None, "asset") for alias in node.names
            )
        elif isinstance(node, ast.Import):
            module_bound = module_bound or any(
                alias.name == "lakana" and alias.asname in (None, "lakana") for alias in node.names
            )
    return name_bound, module_bound


def _is_asset(decorator: ast.expr, name_bound: bool, module_bound: bool) -> bool:
    """Tell whether a decorator is `lakana.asset`, by the rule deploy uses.

    Parameters
    ----------
    decorator
        One decorator expression.
    name_bound
        `_bindings`' first value.
    module_bound
        `_bindings`' second value.

    Returns
    -------
    bool
        `True` for ``@asset(...)`` after ``from lakana import asset`` and
        ``@lakana.asset(...)`` after ``import lakana``.
    """
    target = decorator.func if isinstance(decorator, ast.Call) else decorator
    if isinstance(target, ast.Name):
        return target.id == "asset" and name_bound
    return (
        isinstance(target, ast.Attribute)
        and target.attr == "asset"
        and isinstance(target.value, ast.Name)
        and target.value.id == "lakana"
        and module_bound
    )


def _as_floats(dtype: _DataType) -> _DataType:
    """Replace every decimal in a column type by ``Float64``, however deeply it is nested.

    Parameters
    ----------
    dtype
        A Polars data type, a class such as ``pl.Int64`` or an instance.

    Returns
    -------
    polars.DataType
        `dtype` itself when it holds no decimal (so the caller can tell nothing
        changes); otherwise a copy of the same shape with ``Float64`` where a
        decimal was: lists, fixed-size arrays, structs and, in Polars 2, maps.
    """
    import polars as pl  # lazy: the SDK works without the assets extra

    if dtype.is_decimal():
        return pl.Float64
    if isinstance(dtype, pl.List):
        inner = _as_floats(dtype.inner)
        return dtype if inner is dtype.inner else pl.List(inner)
    if isinstance(dtype, pl.Array):
        inner = _as_floats(dtype.inner)
        return dtype if inner is dtype.inner else pl.Array(inner, dtype.size)
    if isinstance(dtype, pl.Struct):
        old = dtype.fields
        new = [_as_floats(field.dtype) for field in old]
        if all(a is field.dtype for a, field in zip(new, old, strict=True)):
            return dtype
        return pl.Struct([pl.Field(field.name, a) for a, field in zip(new, old, strict=True)])
    map_type = getattr(pl, "Map", None)  # Polars 2 only; in 1.x a map is a list of structs
    if map_type is not None and isinstance(dtype, map_type):
        old_key, old_value = cast(Any, dtype).key, cast(Any, dtype).value
        key, value = _as_floats(old_key), _as_floats(old_value)
        return dtype if key is old_key and value is old_value else map_type(key, value)
    return dtype


def _raise_input_error(
    exc: LakanaError | TimeoutError,
    parameter: str,
    what: str,
    *,
    training_set: bool,
    batched: bool,
) -> NoReturn:
    """Raise a failed read of an input in words, with the hint that says what to do.

    Parameters
    ----------
    exc
        What the query API raised, or the wait's timeout.
    parameter
        The function parameter the read is for.
    what
        What the read reads, for the message.
    training_set
        Whether the read is a training set's.
    batched
        Whether the read is in batches: the hints about reading a whole input into memory do
        not apply to it.

    Raises
    ------
    InputError
        Always, with `exc` as its cause.
    """
    reason = str(exc) or type(exc).__name__
    cause = exc.cause if isinstance(exc, QueryFailed) else None
    hints = _TRAINING_SET_SIZE_HINTS if training_set else _INPUT_SIZE_HINTS
    hint = "" if batched else hints.get(cause or "", "")
    if training_set and isinstance(exc, QueryFailed) and cause not in _NO_TRAINING_SET_HINT:
        hint = _TRAINING_SET_HINT
    if cause == "permission_denied" or isinstance(exc, PermissionDenied):
        hint = _RUN_REFUSED_HINTS.get(reason) or (
            _TRAINING_SET_REFUSED_HINT if training_set else INPUT_REFUSED_HINT.format(table=what)
        )
    raise InputError(f"reading input {parameter!r} ({what}) failed: {reason}{hint}") from exc


def _frame(
    arrow: pa.Table,
    parameter: str,
    decimals: str,
    *,
    training_set: bool,
    ordered: tuple[str, ...] = (),
    outcome: bool = False,
) -> pl.DataFrame:
    """Convert a read's rows, or one part of them, into what the function gets.

    Parameters
    ----------
    arrow
        The rows.
    parameter
        The function parameter the read is for.
    decimals
        ``float``: decimal columns are cast to ``Float64``; ``exact``: left as they are.
    training_set
        Whether the read is a training set's: a column name it holds twice (ignoring case) is
        refused in words.
    ordered
        A scoring set's feature columns: they come last, in this order, after the spine's. A
        column the rows hold twice (ignoring case) is refused in words.
    outcome
        Whether the read is an outcome set's: a column the rows hold twice (ignoring case), a
        spine column with the name of one the outcome set adds, is refused in words.

    Returns
    -------
    pl.DataFrame
        The rows.

    Raises
    ------
    TrainingSetRefused
        If a training set's rows hold a column name twice.
    ScoringSetRefused
        If a scoring set's rows hold a column name twice.
    OutcomeSetRefused
        If an outcome set's rows hold a column name twice.
    """
    import polars as pl  # lazy: the SDK works without the assets extra

    if training_set or ordered or outcome:
        seen: set[str] = set()
        for name in arrow.column_names:
            if name.casefold() in seen:
                if outcome:
                    raise OutcomeSetRefused(
                        OUTCOME_SET_DUPLICATE.format(parameter=parameter, column=name)
                    )
                if ordered:
                    raise ScoringSetRefused(
                        SCORING_SET_DUPLICATE.format(parameter=parameter, column=name)
                    )
                raise TrainingSetRefused(
                    TRAINING_SET_DUPLICATE.format(parameter=parameter, column=name)
                )
            seen.add(name.casefold())
    frame = pl.from_arrow(arrow)
    assert isinstance(frame, pl.DataFrame)  # nosec B101 -- a Table always converts to a DataFrame
    if ordered:
        last = [column for column in ordered if column in frame.columns]
        frame = frame.select([c for c in frame.columns if c not in last] + last)
    if decimals == "exact":
        return frame
    floats: dict[str, Any] = {
        name: new for name, dtype in frame.schema.items() if (new := _as_floats(dtype)) is not dtype
    }
    return frame.cast(cast(Any, floats)) if floats else frame


@dataclass
class _ReadLog:
    """What the harness's reads were: each parameter's query runs and the schema it received.

    Parameters
    ----------
    runs
        Each parameter to the ids of the query runs that read it, in order.
    schemas
        Each parameter to the Arrow schema of its result (of its first part, for a read in
        parts), as the query API gave it.
    """

    runs: dict[str, list[str]] = field(default_factory=dict)
    schemas: dict[str, pa.Schema] = field(default_factory=dict)


def _read_query(
    client: Client,
    description: TaskDescription,
    parameter: str,
    what: str,
    sql: str,
    decimals: str,
    *,
    training_set: bool = False,
    log: _ReadLog | None = None,
    ordered: tuple[str, ...] = (),
    outcome: bool = False,
) -> pl.DataFrame | _Batches:
    """Run one read through the query API, with the task's token, and convert the result.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    parameter
        The function parameter the read is for.
    what
        What the read reads, for the message: a table's name, or a training set's tables.
    sql
        The read query.
    decimals
        ``float``: decimal columns are cast to ``Float64``; ``exact``: left as they are.
    training_set
        Whether the read is a training set's: a failure in the query engine then says what to
        check, and a column name the result holds twice (ignoring case) is refused in words.
    log
        Where to note the query run and the schema it gave; `None` notes nothing.
    ordered
        A scoring set's feature columns, put last in this order (`_frame`).
    outcome
        Whether the read is an outcome set's (`_frame`).

    Returns
    -------
    pl.DataFrame or _Batches
        The result, as the run principal may see it; for the input the description reads in
        batches, its parts, each fetched when the function asks for it.

    Raises
    ------
    InputError
        If the query is refused, fails or times out.
    TrainingSetRefused
        If a training set's result holds a column name twice.
    """
    rows = description.batched.get(parameter)
    try:
        run = (
            client.queries.submit(description.environment, sql)
            if rows is None
            else client.queries.submit(description.environment, sql, batch_rows=rows)
        )
        if log is not None:
            log.runs.setdefault(parameter, []).append(str(run.id))
        status = run.wait(timeout=description.request_timeout_seconds)
        if rows is None:
            arrow = run.result()
    except (LakanaError, TimeoutError) as exc:
        _raise_input_error(
            exc, parameter, what, training_set=training_set, batched=rows is not None
        )
    if rows is None:
        if log is not None:
            log.schemas[parameter] = arrow.schema
        return _frame(
            arrow, parameter, decimals, training_set=training_set, ordered=ordered, outcome=outcome
        )

    def parts() -> Iterator[pl.DataFrame]:
        """Fetch and convert each part in turn; a status without parts is one whole result.

        Yields
        ------
        pl.DataFrame
            The next part.

        Raises
        ------
        InputError
            If a part cannot be fetched.
        TrainingSetRefused
            If a training set's part holds a column name twice.
        """
        count = status.result_parts
        numbers: list[int | None] = [None] if count is None else list(range(count))
        for number in numbers:
            try:
                arrow = run.result() if number is None else run.result_part(number)
            except (LakanaError, TimeoutError) as exc:
                _raise_input_error(exc, parameter, what, training_set=training_set, batched=True)
            if log is not None:
                log.schemas.setdefault(parameter, arrow.schema)
            yield _frame(
                arrow,
                parameter,
                decimals,
                training_set=training_set,
                ordered=ordered,
                outcome=outcome,
            )

    return _Batches(parameter, parts())


def _read_input(
    client: Client,
    description: TaskDescription,
    parameter: str,
    table: str,
    decimals: str,
    log: _ReadLog | None = None,
) -> pl.DataFrame | _Batches:
    """Read one declared input through the query API.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    parameter
        The function parameter the input is for.
    table
        The dotted table name.
    decimals
        ``float``: decimal columns are cast to ``Float64``; ``exact``: left as they are.
    log
        Where to note the read's query run; `None` notes nothing.

    Returns
    -------
    pl.DataFrame or _Batches
        The whole table, as the run principal may see it, or its parts for a batched input.

    Raises
    ------
    InputError
        If the query is refused, fails or times out.
    """
    sql = f"SELECT * FROM {_quoted(table)}"  # nosec B608 -- every component is quoted
    return _read_query(client, description, parameter, table, sql, decimals, log=log)


def _read_training_set(
    client: Client,
    description: TaskDescription,
    parameter: str,
    decimals: str,
    log: _ReadLog | None = None,
) -> pl.DataFrame | _Batches:
    """Read one training set: run the point-in-time read the worker built, as the task's token.

    The query API applies the run principal's grants, row filters and masks to every table the
    read names, and the token reads only the tables the deployed manifest names for it.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    parameter
        The training set's parameter.
    decimals
        ``float``: decimal columns are cast to ``Float64``; ``exact``: left as they are.
    log
        Where to note the read's query run and its schema; `None` notes nothing.

    Returns
    -------
    pl.DataFrame or _Batches
        One row per spine row, with the features as of its time; its parts when batched.

    Raises
    ------
    InputError
        If the query is refused, fails or times out.
    TrainingSetRefused
        If the result holds a column name twice.
    """
    read = description.training_sets[parameter]
    what = "training set of " + ", ".join(read.tables)
    return _read_query(
        client, description, parameter, what, read.sql, decimals, training_set=True, log=log
    )


def _read_scoring_set(
    client: Client,
    description: TaskDescription,
    parameter: str,
    decimals: str,
    log: _ReadLog | None = None,
    version: int | None = None,
) -> pl.DataFrame | _Batches:
    """Read one scoring set: the worker's point-in-time read, as the task's token.

    The read joins exactly the features of the model version the task loads; the function gets
    the spine's columns, then those features in the model's order.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    parameter
        The scoring set's parameter.
    decimals
        ``float`` or ``exact``.
    log
        Where to note the read's query run and its schema; `None` notes nothing.
    version
        The version whose read to run, for a model input whose pointers name several; `None`
        runs the read of the version the input loads.

    Returns
    -------
    pl.DataFrame or _Batches
        One row per spine row, with the features as of its time; its parts when batched.

    Raises
    ------
    InputError
        If the query is refused, fails or times out.
    """
    read = description.scoring_sets[parameter]
    read = read if version is None else read.versions[version]
    what = "scoring set of " + ", ".join(read.tables)
    return _read_query(
        client, description, parameter, what, read.sql, decimals, log=log, ordered=read.columns
    )


def _read_outcome_set(
    client: Client,
    description: TaskDescription,
    parameter: str,
    decimals: str,
    log: _ReadLog | None = None,
) -> pl.DataFrame | _Batches:
    """Read one outcome set: the worker's read for the run's time, as the task's token.

    The query API applies the run principal's grants, row filters and masks to the spine and the
    outcome table, as for a training set.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    parameter
        The outcome set's parameter.
    decimals
        ``float`` or ``exact``.
    log
        Where to note the read's query run and its schema; `None` notes nothing.

    Returns
    -------
    pl.DataFrame or _Batches
        One row per spine row, with its outcome and its state; its parts when batched.

    Raises
    ------
    InputError
        If the query is refused, fails or times out.
    OutcomeSetRefused
        If the spine has a column with the name of one the outcome set adds.
    """
    read = description.outcome_sets[parameter]
    what = "outcome set of " + ", ".join(read.tables)
    return _read_query(
        client, description, parameter, what, read.sql, decimals, log=log, outcome=True
    )


def _load_model_input(
    client: Client,
    description: TaskDescription,
    workspace: Workspace,
    parameter: str,
    name: str,
    *,
    version: int | None = None,
    pointer: str | None = None,
) -> Model:
    """Load one model input: its record first, then its file, under this project's trust rules.

    A version stored with pickle is refused before its file is fetched unless this project's
    ``models.load_pickle`` names the model; a skops file is checked against this project's
    ``models.skops_trusted`` before it is read. A library version other than the record's is
    one line on stderr.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    workspace
        The attempt's directories.
    parameter
        The input's parameter.
    name
        The model's dotted name.
    version
        The version to load, for a model input whose pointers name several; `None` loads the
        input's own version.
    pointer
        The pointer that named the version, which the model's `pointer` says; `None` for none.

    Returns
    -------
    Model
        The loaded model with the version's features, params and metrics.

    Raises
    ------
    InputError
        For a record that cannot be read or a file that cannot be fetched.
    ModelRefused
        For a model that may not or cannot be loaded, in words.
    """
    number = description.input_versions[parameter] if version is None else version
    try:
        record = client.models.versions.get(description.environment, name, version=number)
    except (LakanaError, OSError) as exc:
        reason = str(exc) or type(exc).__name__
        raise InputError(
            f"reading input {parameter!r} ({name}, version {number}) failed: {reason}"
        ) from exc
    allow_pickle = name in description.load_pickle
    if record.format == "pickle" and not allow_pickle:
        raise ModelRefused(PICKLE_NOT_ALLOWED.format(name=name, version=number))
    path = fetch_artifact(client, description, workspace, parameter, name, version=version)
    try:
        model = load_model(
            path,
            name,
            number,
            record.format,
            model_class=record.model_class,
            skops_trusted=description.skops_trusted,
            allow_pickle=allow_pickle,
        )
    except ValueError as exc:
        raise ModelRefused(str(exc)) from exc
    warning = library_warning(name, number, record.library, record.library_version)
    if warning is not None:
        _stderr(warning)
    return Model._loaded(
        model,
        format=record.format,
        version=number,
        features=tuple(Feature(f.name, f.type) for f in record.features),
        params=record.params,
        metrics=record.metrics,
        runs_code=record.runs_code,
        pointer=pointer,
    )


def _sources(description: TaskDescription) -> dict[str, int | tuple[int, ...] | None]:
    """Name what the task read, for lineage.

    Parameters
    ----------
    description
        The task description.

    Returns
    -------
    dict
        Each input's dotted name to the artifact or model version the worker resolved
        for it (each version, sorted, of a model input whose pointers name several), `None`
        for a table (the harness does not know its snapshot), and every table a training, a
        scoring or an outcome set reads (its spine and each feature table, of every version, or
        its outcome table), `None` too.
        The version is the description's, never one the function supplies.
    """
    sources: dict[str, int | tuple[int, ...] | None] = {
        name: description.input_versions.get(parameter)
        for parameter, name in description.inputs.items()
    }
    for parameter, pointed in description.models.items():
        numbers = sorted({named.version for named in pointed})
        sources[description.inputs[parameter]] = numbers[0] if len(numbers) == 1 else tuple(numbers)
    for tables in (
        *(read.tables for read in description.training_sets.values()),
        *(read.tables for read in description.scoring_sets.values()),
        *(read.tables for read in description.outcome_sets.values()),
        *(
            each.tables
            for read in description.scoring_sets.values()
            for each in read.versions.values()
        ),
    ):
        for table in tables:
            sources.setdefault(table, None)
    return sources


def _one_each(description: TaskDescription) -> dict[str, int | None]:
    """Name what an artifact or a model task read, for lineage: one version per source.

    Parameters
    ----------
    description
        The task description of an artifact or a model asset, which never scores with several
        versions of one model: Lakana's prediction columns, and with them the shadows, are for
        a table asset only.

    Returns
    -------
    dict
        `_sources`, in which no source has several versions for such a task.
    """
    return cast("dict[str, int | None]", _sources(description))


def _to_arrow(
    result: object,
    *,
    columns_optional: bool = False,
    where: str = "what the asset returned",
    first: pa.Schema | None = None,
) -> pa.Table:
    """Validate what the function returned and convert it for the upload.

    Parameters
    ----------
    result
        The function's return value.
    columns_optional
        Accept a result without columns (an append or a merge: its source may have had
        nothing new); the caller decides what such a result means.
    where
        What the result is, for the refusal of a column without a type (`NULL_COLUMN`).
    first
        Batch 0's converted schema, for a later batch: a column of type ``null`` that batch 0
        has takes batch 0's type of it.

    Returns
    -------
    pa.Table
        The rows, with types the platform accepts.

    Raises
    ------
    InvalidResult
        Unless `result` is a `polars.DataFrame` or a `pyarrow.Table` with at least one column
        (unless `columns_optional`) and only column types a table can store; a column of type
        ``null`` is refused unless `first` gives its type.
    """
    if isinstance(result, pa.RecordBatchReader):
        raise InvalidResult(_READER)
    if isinstance(result, pa.Table):
        if result.num_columns == 0 and not columns_optional:
            raise InvalidResult("the asset returned a table without columns")
        return _storable(_typed(result, where, first))
    raw = _polars_to_arrow(result, columns_optional=columns_optional)
    return _storable(_typed(raw, where, first))


def _typed(table: pa.Table, where: str, first: pa.Schema | None) -> pa.Table:
    """Give each column of type ``null`` (every value missing) batch 0's type, or refuse it.

    Parameters
    ----------
    table
        The rows, before `_storable`.
    where
        What the rows are, for the refusal.
    first
        Batch 0's schema; `None` for a whole result or batch 0 itself.

    Returns
    -------
    pa.Table
        The rows; a column that batch 0 has takes its type (nullable: the comparison with
        batch 0 checks the nulls).

    Raises
    ------
    InvalidResult
        For a column of type ``null`` where nothing gives its type: in a whole result or batch
        0 (`NULL_COLUMN`), or in a later batch when batch 0 lacks the column
        (`NULL_COLUMN_ADDED`; the plain path names a different set of columns before it gets
        here).
    """
    for index, column in enumerate(table.schema):
        if not pa.types.is_null(column.type):
            continue
        if first is None:
            raise InvalidResult(NULL_COLUMN.format(column=shown(column.name), where=where))
        if column.name not in first.names:
            # Batch 0 sets the columns; a type would not make this one fit.
            raise InvalidResult(NULL_COLUMN_ADDED.format(column=shown(column.name), where=where))
        typed = first.field(column.name).with_nullable(True)
        table = table.set_column(index, typed, table.column(index).cast(typed.type))
    return table


def _polars_to_arrow(result: object, *, columns_optional: bool) -> pa.Table:
    """Check a returned polars DataFrame's column types and convert it to Arrow.

    Parameters
    ----------
    result
        The function's return value, which is not a `pyarrow.Table`.
    columns_optional
        Accept a DataFrame without columns.

    Returns
    -------
    pa.Table
        The rows as Arrow, not yet converted to types the platform accepts.

    Raises
    ------
    InvalidResult
        Unless `result` is a `polars.DataFrame` whose column types a table can store.
    """
    import polars as pl  # lazy: the SDK works without the assets extra

    if isinstance(result, pl.LazyFrame):
        raise InvalidResult(
            "the asset returned a polars LazyFrame; call .collect() and return the DataFrame"
        )
    if not isinstance(result, pl.DataFrame):
        kind = type(result)
        module_name = str(getattr(kind, "__module__", None))
        if module_name.split(".")[0] == "pandas" and kind.__name__ == "DataFrame":
            raise InvalidResult("the asset returned a pandas DataFrame; return pl.from_pandas(df)")
        raise InvalidResult(
            "the asset must return a polars DataFrame or a pyarrow Table, got "
            f"{module_name}.{kind.__qualname__}"
        )
    if result.width == 0 and not columns_optional:
        raise InvalidResult("the asset returned a DataFrame without columns")
    extension = getattr(pl, "Extension", None)  # Polars 2 only
    for name, dtype in result.schema.items():
        if dtype in (pl.Object, pl.Unknown):
            raise InvalidResult(
                f"column {name!r} has type {dtype}, which cannot be stored in a table"
            )
        label = shown(name)
        if str(dtype) in ("Int128", "UInt128"):
            # `to_arrow()` would fail with a raw `ArrowInvalid: ... '_pli128'`.
            raise InvalidResult(
                f"column '{label}' has type {dtype}, which cannot be stored in a table; cast it "
                f"to Int64 (pl.col('{label}').cast(pl.Int64)), or to a decimal such as "
                "pl.Decimal(38, 0) if the values do not fit into 64 bits"
            )
        if extension is not None and isinstance(dtype, extension):
            raise InvalidResult(
                f"column '{label}' has type Extension, which cannot be stored in a table; take "
                f"its stored values with pl.col('{label}').ext.storage() and cast them to a "
                "type a table stores"
            )
    return pa.table(result)


def _storable(table: pa.Table) -> pa.Table:
    """Convert view and nanosecond columns, then check every column type.

    Parameters
    ----------
    table
        The rows.

    Returns
    -------
    pa.Table
        The rows, with types the platform accepts.

    Raises
    ------
    InvalidResult
        If a column has a type a table cannot store, or nanoseconds a microsecond timestamp
        would lose.
    """
    try:
        converted = normalize_view_columns(cast_timestamp_ns_columns_to_us(table))
        schema_to_columns(converted.schema)
    except ValidationError as exc:
        raise InvalidResult(str(exc)) from exc
    return converted


def _check_watermark_column(table: pa.Table, column: str) -> None:
    """Require the watermark column in the result, with a type a watermark can have.

    Parameters
    ----------
    table
        The converted result.
    column
        The asset's `watermark` column.

    Raises
    ------
    InvalidResult
        If the column is missing or its type is not one of `WATERMARK_TAGS`.
    """
    if column not in table.column_names:
        raise InvalidResult(
            f"watermark column `{shown(column)}` is not a column of what the asset returned; "
            "return it, or change the asset's watermark="
        )
    (described,) = schema_to_columns(table.select([column]).schema)
    kind = str(described["type"])
    if kind.split("(")[0] not in WATERMARK_TAGS:
        raise InvalidResult(
            f"watermark column `{shown(column)}` is a {kind}; it must be one of "
            f"{', '.join(WATERMARK_TAGS)}"
        )


def _check_merge_rows(table: pa.Table, key: tuple[str, ...]) -> None:
    """Refuse a merge the server would refuse, with advice a Python asset can follow.

    The server checks the same and stays the authority; it words its refusals for a caller
    that sends batches. Key columns the result does not have, null keys (the server counts them
    before it looks for repeats) and nested key types are left to the server.

    Parameters
    ----------
    table
        The converted result.
    key
        The merge key's columns.

    Raises
    ------
    InvalidResult
        For a key of several columns with more than `COMPOSITE_KEY_MAX_ROWS` rows, or a key
        that repeats.
    """
    if len(key) > 1 and table.num_rows > COMPOSITE_KEY_MAX_ROWS:
        raise InvalidResult(
            f"a merge on a key of several columns takes at most {COMPOSITE_KEY_MAX_ROWS:,} rows "
            f"per run, and the asset returned {table.num_rows:,}. Merge on one key column (a "
            "column that holds the whole key), or return fewer rows per run: give the asset a "
            "watermark= and return only the rows past ctx.watermark(), and load the history in "
            f"parts of at most {COMPOSITE_KEY_MAX_ROWS:,} rows"
        )
    if set(key) <= set(table.column_names) and any(table.column(c).null_count for c in key):
        return  # the server names null keys first, with their count
    _check_repeated_keys(table, key)


def _check_repeated_keys(table: pa.Table, key: tuple[str, ...]) -> None:
    """Refuse a result whose key repeats, with advice a Python asset can follow.

    Parameters
    ----------
    table
        The converted result.
    key
        The key's columns.

    Raises
    ------
    InvalidResult
        For a key that repeats; a key type pyarrow cannot group is left to the server.
    """
    if not set(key) <= set(table.column_names) or table.num_rows < 2:
        return
    try:
        groups = table.select(list(key)).group_by(list(key)).aggregate([([], "count_all")])
    except (pa.ArrowNotImplementedError, pa.ArrowInvalid, pa.ArrowTypeError):
        return  # a key type the server refuses with its own words
    repeated = sum(count for count in groups.column("count_all").to_pylist() if count > 1)
    if repeated:
        columns = ", ".join(f"`{shown(column)}`" for column in key)
        subset = ", ".join(repr(column) for column in key)
        raise InvalidResult(
            f"key {columns} repeats in {repeated} rows of what the asset returned; return one "
            f"row per key, for example with `df.unique(subset=[{subset}], keep='last')`"
        )


def _check_history_rows(
    table: pa.Table, key: tuple[str, ...], dotted: str, valid_from: str | None = None
) -> None:
    """Refuse a history write the server would refuse, with advice a Python asset can follow.

    Parameters
    ----------
    table
        The converted result.
    key
        The natural key's columns.
    dotted
        The asset's table, which names its surrogate key column.
    valid_from
        The asset's `valid_from` column, or `None`; when it is a reserved name, the advice says
        to change it too.

    Raises
    ------
    InvalidResult
        For a column named like one a history write adds (in any case), a null key, or a key
        that repeats. Missing key columns and key types are left to the server.
    """
    surrogate = f"{dotted.rsplit('.', 1)[-1]}_key"
    reserved = {"valid_from", "valid_to", "is_current", surrogate.casefold()}
    for name in table.column_names:
        if name.casefold() in reserved:
            also = (
                f", and set `valid_from='source_{shown(name)}'` in `@asset(...)` too"
                if name == valid_from
                else ""
            )
            raise InvalidResult(
                f"Column `{shown(name)}` of what the asset returned has a name "
                f'`write="history"` adds itself (valid_from, valid_to, is_current, {surrogate}); '
                f"rename it, for example with `df.rename({{{name!r}: 'source_{shown(name)}'}})`"
                f"{also}"
            )
    for column in key:
        if column in table.column_names and table.column(column).null_count:
            raise InvalidResult(
                f"key column `{shown(column)}` is null in {table.column(column).null_count} rows "
                "of what the asset returned; every version needs its key"
            )
    _check_repeated_keys(table, key)


def _store_artifact(
    client: Client, description: TaskDescription, output: Output, result: object
) -> dict[str, object]:
    """Validate an artifact asset's return value, upload it and build the record.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    output
        The attempt's output directory.
    result
        The function's return value.

    Returns
    -------
    dict
        The ``succeeded`` record of an artifact asset.

    Raises
    ------
    Failure
        Phase ``validate`` for a bad return value (`InvalidResult`); phase
        ``upload`` for a tree the scan refuses (`InvalidResult`, the scan's own
        text), an upload the server refuses (`UploadRefused`) or any other SDK
        error.
    InvalidResult
        Raised for a refused tree and wrapped in a `Failure` of phase ``upload``.
    UploadRefused
        Raised for a refused upload and wrapped in a `Failure` of phase ``upload``.
    """
    with _Phase("validate"):
        directory, entry = pin(result, output)
    with _Phase("upload"):
        _raise_if_stopped()
        try:
            stored = upload_pinned(client, description, _one_each(description), directory, entry)
        except ManifestError as exc:
            raise InvalidResult(str(exc)) from exc
        except ValidationError as exc:
            raise UploadRefused(str(exc)) from exc
        _decide()
    return {
        "status": "succeeded",
        "output": "artifact",
        "version": stored.version,
        "manifest_sha256": stored.manifest_sha256,
    }


NOT_A_MODEL = 'an asset with output="model" returns lakana.Model(...), got {type}'
"""Why a model asset's return value is refused."""
FEATURES_NOT_TRAINED = (
    "features= names {names}, which training set {parameter!r} does not give; name columns of "
    "its feature tables: {columns}"
)
"""Why `Model(features=...)` naming a column its one training set does not give is refused."""
FEATURES_NOT_IN_SETS = (
    "features= names {names}, which none of the training sets gives; name columns of their "
    "feature tables: {columns}"
)
"""Why `Model(features=...)` naming a column no training set gives is refused."""
FEATURES_WHICH_SET = (
    "the asset has {count} training sets; say which columns the model uses with "
    "lakana.Model(model, features=[...])"
)
"""Why a model asset with several training sets must name its features."""
_MAX_CLASS = 255
_MAX_LIBRARY_VERSION = 64


def _feature_columns(description: TaskDescription) -> dict[str, list[str]]:
    """Name each training set's feature columns, as the worker's read takes them.

    Parameters
    ----------
    description
        The task description.

    Returns
    -------
    dict
        Each training set's parameter to its feature tables' columns, in order.
    """
    return {
        parameter: [column for feature in read.features for column in feature.columns]
        for parameter, read in description.training_sets.items()
    }


def _chosen_features(model: Model, trained: dict[str, list[str]]) -> list[tuple[str, str | None]]:
    """Decide the model's features and the training set each comes from.

    Parameters
    ----------
    model
        What the function returned.
    trained
        Each training set's feature columns (`_feature_columns`).

    Returns
    -------
    list of tuple
        Each feature's name and its training set's parameter (`None` without a training set),
        in order.

    Raises
    ------
    InvalidResult
        With `FEATURES_WHICH_SET` when several training sets give columns and `features=` is
        not given, `FEATURES_NOT_TRAINED` or `FEATURES_NOT_IN_SETS` for a name no training set
        gives.
    """
    given = model._features_given
    if not trained:
        return [(name, None) for name in given or ()]
    if given is None:
        if len(trained) > 1:
            raise InvalidResult(FEATURES_WHICH_SET.format(count=len(trained)))
        ((parameter, columns),) = trained.items()
        return [(column, parameter) for column in columns]
    source = {
        column: parameter
        for parameter, columns in reversed(list(trained.items()))
        for column in columns
    }
    missing = [name for name in given if name not in source]
    if missing:
        names = ", ".join(f"`{shown(name)}`" for name in missing)
        if len(trained) == 1:
            ((parameter, columns),) = trained.items()
            raise InvalidResult(
                FEATURES_NOT_TRAINED.format(
                    names=names, parameter=parameter, columns=_listed(columns)
                )
            )
        everything = [column for columns in trained.values() for column in columns]
        raise InvalidResult(FEATURES_NOT_IN_SETS.format(names=names, columns=_listed(everything)))
    return [(name, source[name]) for name in given]


def _feature_type(schema: pa.Schema | None, name: str) -> str | None:
    """Name a feature's type as the read's result had it.

    Parameters
    ----------
    schema
        The schema of the training set's result; `None` when the function never read it.
    name
        The column.

    Returns
    -------
    str or None
        Its type in the table's terms (`_type_name`); `None` when the schema lacks it or its
        type has no such name.
    """
    if schema is None:
        return None
    index = schema.get_field_index(name)
    if index < 0:
        return None
    try:
        return _type_name(schema.field(index))
    except (ValueError, TypeError, KeyError, NotImplementedError, pa.ArrowException):
        return None


def _bounded_text(value: str | None, limit: int) -> str | None:
    """Keep a text for the record only when the server takes it.

    Parameters
    ----------
    value
        The text.
    limit
        Its most characters.

    Returns
    -------
    str or None
        `value` when it has 1 to `limit` printable characters; `None` otherwise.
    """
    if value is None or not 0 < len(value) <= limit or not value.isprintable():
        return None
    return value


def _model_record(
    description: TaskDescription,
    saved: SavedModel,
    features: list[tuple[str, str | None]],
    log: _ReadLog,
    params: dict[str, str | int | float | bool],
    metrics: dict[str, float],
) -> dict[str, object]:
    """Build the training record the model commit sends.

    Parameters
    ----------
    description
        The task description.
    saved
        The written model file.
    features
        Each feature and its training set (`_chosen_features`).
    log
        The reads' query runs and schemas.
    params
        The params, from `Model` and `log_params`.
    metrics
        The metrics, from `log_metrics`.

    Returns
    -------
    dict
        The record, as `lakana.resources.models.Models.store` takes it. The server checks it
        whole, and takes what the reads saw from the query runs themselves.
    """
    return {
        "format": saved.format,
        "library": _bounded_text(saved.library, 128),
        "library_version": _bounded_text(saved.library_version, _MAX_LIBRARY_VERSION),
        "model_class": _bounded_text(saved.model_class, _MAX_CLASS),
        "features": [
            {
                "name": name,
                "type": None
                if parameter is None
                else _feature_type(log.schemas.get(parameter), name),
            }
            for name, parameter in features
        ],
        "training_sets": [
            {
                "parameter": parameter,
                "spine": read.spine,
                "time": read.time,
                "tables": [
                    {
                        "table": feature.table,
                        "key": list(feature.key),
                        "time": feature.time,
                        "columns": list(feature.columns),
                    }
                    for feature in read.features
                ],
            }
            for parameter, read in description.training_sets.items()
            if read.spine is not None and read.time is not None
        ],
        "reads": {parameter: list(runs) for parameter, runs in log.runs.items()},
        "params": params,
        "metrics": metrics,
    }


def _store_model(
    client: Client,
    description: TaskDescription,
    output: Output,
    result: object,
    log: _ReadLog,
    logged: context.ModelLog,
) -> dict[str, object]:
    """Validate a model asset's return value, save the model, store it with its record.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    output
        The attempt's output directory; the model file is written into a new directory in it.
    result
        The function's return value.
    log
        The reads' query runs and schemas.
    logged
        What `lakana.log_metrics` and `lakana.log_params` collected.

    Returns
    -------
    dict
        The ``succeeded`` record of a model asset.

    Raises
    ------
    Failure
        Phase ``validate`` for a value that is no `lakana.Model`, features no training set
        gives or more than 2,000 of them, a param given twice, a model without a safe format
        or a format whose library is missing, or types skops does not trust (`InvalidResult`);
        phase ``upload`` for a commit the server refuses (`UploadRefused`, which repeats),
        a version whose params and metrics are still not in their tables after the store
        repeated its commit once (`TrackingIncomplete`: another attempt may succeed), or any
        other SDK error (a 409 or a 503 of the commit: another attempt may succeed).
    InvalidResult
        Raised for a refused value and wrapped in a `Failure` of phase ``validate``.
    UploadRefused
        Raised for a refused commit and wrapped in a `Failure` of phase ``upload``.
    TrackingIncomplete
        Raised for a version that stays untracked and wrapped in a `Failure` of phase
        ``upload``.
    """
    with _Phase("validate"):
        if not isinstance(result, Model):
            kind = type(result)
            raise InvalidResult(
                NOT_A_MODEL.format(type=f"{getattr(kind, '__module__', '?')}.{kind.__qualname__}")
            )
        features = _chosen_features(result, _feature_columns(description))
        if len(features) > MAX_FEATURES:
            raise InvalidResult(
                TOO_MANY.format(count=len(features), what="features", limit=MAX_FEATURES)
            )
        for name in logged.params:
            if name in result.params:
                raise InvalidResult(LOGGED_TWICE.format(what="param", name=name))
        params = {**result.params, **logged.params}
        if len(params) > MAX_PARAMS:
            raise InvalidResult(TOO_MANY.format(count=len(params), what="params", limit=MAX_PARAMS))
        directory = Path(tempfile.mkdtemp(prefix="model-", dir=output.path))
        try:
            chosen = result.format or choose_format(result.model)
            saved = save_model(
                result.model, chosen, directory, skops_trusted=description.skops_trusted
            )
        except ValueError as exc:
            raise InvalidResult(str(exc)) from exc
        record = _model_record(description, saved, features, log, params, dict(logged.metrics))
        pinned, entry = pin(directory / saved.file, output)
    with _Phase("upload"):
        _raise_if_stopped()
        try:
            stored = upload_pinned(
                client, description, _one_each(description), pinned, entry, record=record
            )
        except ValidationError as exc:
            raise UploadRefused(str(exc)) from exc
        _decide()
        if stored.tracked is False:
            raise TrackingIncomplete(
                NOT_TRACKED.format(version=stored.version, table=description.table)
            )
    return {
        "status": "succeeded",
        "output": "model",
        "version": stored.version,
        "manifest_sha256": stored.artifact.manifest_sha256,
    }


def _upload_message(exc: ValidationError, table: str, write: str) -> str:
    """Word a refused upload for the task's error.

    A `table` asset replaces its table with ``evolve_schema`` off unless it
    says ``@asset(evolve_schema=True)``, so without that a changed output schema
    is refused for good. The schema mismatch is recognised by the error type the
    server returns, not by its wording, and the harness writes its own advice,
    which names the decorator's option. Only a replace may take that option (deploy refuses
    it otherwise), so an append, a merge or a history write is told what it can do instead. An
    append meets the mismatch only in a race: another writer created the table between its first
    run's read and its upload.

    Parameters
    ----------
    exc
        The refusal.
    table
        The asset's dotted table name.
    write
        The asset's ``write``: ``replace``, ``append``, ``merge`` or ``history``.

    Returns
    -------
    str
        The server's reason; for a schema mismatch, the harness's explanation
        with the server's detail and the remedy. The server's own advice to
        pass ``evolve_schema`` is cut off when it is there, because a Python
        asset spells it in its decorator; a detail worded differently is kept whole.
    """
    if exc.code != "schema_mismatch":
        return str(exc)
    detail = str(exc).split(_SERVER_ADVICE, 1)[0].strip().rstrip(".")
    cause = f"the asset's output no longer matches the schema of {table}. Server detail: {detail}."
    if write == "history":
        surrogate = f"{table.rsplit('.', 1)[-1]}_key"
        return (
            f"{cause} An asset that keeps history cannot change its table's schema: make the "
            f"asset return the columns and types {table} has, except the four columns "
            f'`write="history"` adds (valid_from, valid_to, is_current, {surrogate}), then run '
            "it again."
        )
    if write != "replace":
        return (
            f"{cause} An asset that {write}s cannot change its table's schema: make the asset "
            f"return the columns and types {table} has, then run it again."
        )
    return (
        f"{cause} To let {table} take the new schema, add evolve_schema=True to the asset's "
        "@asset(...) and deploy again (a column the output no longer has is then removed from "
        "the table); otherwise restore the columns and types the table has."
    )


def _import_dependencies() -> None:
    """Import what the harness needs before any repository path is on `sys.path`.

    Everything is imported here, polars and `pyarrow.compute` included, so
    nothing is imported lazily after the repository's own directories exist.

    Raises
    ------
    AssetLoadError
        If polars or another module the harness needs cannot be imported.
    """
    try:
        importlib.import_module("polars")
        importlib.import_module("pyarrow.compute")
    except ImportError as exc:
        if (exc.name or "").split(".")[0] == "polars":
            what = "polars is not installed in the task environment"
        else:
            what = f"the task environment cannot import a module the harness needs ({exc})"
        raise AssetLoadError(
            f"{what}; add lakana[assets] to the project's dependencies and run `uv lock`"
        ) from exc


def run_asset(description: TaskDescription, client: Client, root: Path) -> dict[str, object]:
    """Read the inputs, call the function, validate and upload its result.

    Parameters
    ----------
    description
        The task description.
    client
        The SDK client holding the task's token.
    root
        The unpacked code directory (the working directory).

    Returns
    -------
    dict
        The ``succeeded`` result record.

    Raises
    ------
    Failure
        For anything that goes wrong, including a `BaseException` from the
        user's function; `phase` says where and `cause` holds the original
        (`AssetLoadError`, `InputError`, `InvalidResult`, `UploadRefused`, an
        SDK `Conflict` when the target changed, or the user's own exception).
    InvalidResult
        Raised for a result that cannot be written (a first append or merge without columns)
        and wrapped in a `Failure` of phase ``validate``.
    """
    with contextlib.ExitStack() as stack:
        with _Phase("load"):
            workspace = stack.enter_context(make_workspace(description))
            _import_dependencies()
            source = root / "src"
            # Appended: a repository module never shadows the stdlib, the SDK or a package.
            sys.path.extend([str(root), str(source)] if source.is_dir() else [str(root)])
            function = _load(root, description.asset_path)
        decimals = description.decimals or getattr(function, ASSET_ATTRIBUTE).decimals
        values: dict[str, object] = {}
        # Only a model's record names its reads; no other task notes them.
        log = _ReadLog() if description.output == "model" else None
        per_call = _per_call(description)
        for parameter, name in description.inputs.items():
            if parameter in per_call:
                continue
            with _Phase("inputs"):
                kind = description.input_kinds.get(parameter)
                if kind == "artifact":
                    values[parameter] = fetch_artifact(
                        client, description, workspace, parameter, name
                    )
                elif kind == "model":
                    pointed = description.models.get(parameter)
                    values[parameter] = _load_model_input(
                        client,
                        description,
                        workspace,
                        parameter,
                        name,
                        pointer=pointed[0].pointer if pointed else None,
                    )
                else:
                    values[parameter] = _read_input(
                        client, description, parameter, name, decimals, log
                    )
        for parameter in description.training_sets:
            with _Phase("inputs"):
                values[parameter] = _read_training_set(
                    client, description, parameter, decimals, log
                )
        for parameter in description.scoring_sets:
            if parameter in per_call:
                continue
            with _Phase("inputs"):
                values[parameter] = _read_scoring_set(client, description, parameter, decimals, log)
        for parameter in description.outcome_sets:
            with _Phase("inputs"):
                values[parameter] = _read_outcome_set(client, description, parameter, decimals, log)
        tally = _tally(description)
        if tally is not None:
            # Its key files go when the run ends, whatever ends it; the worker removes the
            # task's directory after a cancel or a kill too.
            stack.enter_context(tally)
        if description.predictions is not None:
            calls = _calls(description, description.predictions)
            loaded: dict[int, Model] = {}

            def values_of(call: _Call) -> dict[str, object]:
                """Read one call's arguments (`_call_values`).

                Parameters
                ----------
                call
                    The call.

                Returns
                -------
                dict
                    Its arguments.
                """
                return _call_values(
                    function,
                    client,
                    description,
                    workspace,
                    decimals,
                    call,
                    values,
                    per_call,
                    loaded,
                )

            if description.yields:
                # The current call's arguments, which `_scored_batches` keeps here so that a
                # batched input's failure reads as phase `inputs` (`_UserCode`).
                current: dict[str, object] = {}
                # Inside the workspace: the generator may still read an artifact input's files.
                written = _upload_batches(
                    client,
                    description,
                    _scored_batches(function, description, calls, values_of, current),
                    current,
                    predicted=True,
                    tally=tally,
                )
                return written
            scored = _scored_frames(function, description, calls, values_of, tally)
            # Final once every call is scored; taken while the key files are still there,
            # and before anything is committed (#1060).
            with _Phase("upload"):
                sizes = None if tally is None else tally.record()
            result = None
        else:
            scored = sizes = None
        logged = context.ModelLog() if description.output == "model" else None
        context._set_model_log(logged)
        try:
            if scored is None:
                with _UserCode(values):
                    if _takes_context(function, description):
                        values["ctx"] = AssetContext(description.watermark, description.run)
                    result = function(**values)
        finally:
            context._set_model_log(None)
        if logged is not None and log is not None and workspace.output is not None:
            return _store_model(client, description, workspace.output, result, log, logged)
        if workspace.output is not None:
            return _store_artifact(client, description, workspace.output, result)
        if description.yields:
            # Inside the workspace: the generator may still read an artifact input's files.
            return _upload_batches(client, description, result, values)
    with _Phase("validate"):
        replaces = description.write == "replace"
        arrow = (
            _to_arrow(result, columns_optional=not replaces)
            if scored is None
            else _stacked(scored, description)
        )
        skips_empty = description.write in ("append", "merge") or (
            description.write == "history" and not description.close_missing
        )
        if skips_empty and arrow.num_rows == 0 and _table_exists(description):
            # Nothing new since the last run: the table stays as it is. The watermark column is
            # not checked here (an empty result may have no columns at all), so an empty result
            # with a wrongly typed watermark column passes; the next run that has rows fails.
            # A history asset with `close_missing` sends an empty result: the server refuses it,
            # rather than close every version.
            return {"status": "succeeded", "snapshot_id": None, "rows": 0}
        if arrow.num_columns == 0 and description.write == "history" and _table_exists(description):
            raise InvalidResult(_NOTHING_TO_CLOSE.format(table=description.table))
        if arrow.num_columns == 0:
            raise InvalidResult(_NOTHING_TO_CREATE.format(table=description.table))
        if description.watermark_column is not None:
            _check_watermark_column(arrow, description.watermark_column)
        if description.write == "merge":
            _check_merge_rows(arrow, description.key)
        if description.write == "history":
            _check_history_rows(arrow, description.key, description.table, description.valid_from)
    with _Phase("upload"):
        return _sized(_upload(client, description, arrow), sizes)


PREDICTION_COLUMN_CLASH = (
    "the asset returned a column `{column}`, and Lakana adds a column of that name for the "
    "model's {role}; rename the asset's column, or Lakana's with "
    "lakana.prediction_columns({role}=...)"
)
"""A returned column named like one Lakana adds (phase ``validate``)."""
POINTER_SCHEMAS = (
    "the rows scored with pointer `{other}` do not have the columns of those scored with "
    "pointer `{first}`: {difference}; return the same columns for every pointer"
)
"""Frames of two pointers that cannot be stacked into one table (phase ``validate``)."""
POINTER_NULLS = (
    "the rows scored with pointer `{other}` have null values in column `{column}`, which those "
    "scored with pointer `{first}` declare not null; fill them (for example with fill_null), or "
    "declare the column nullable for every pointer"
)
"""Rows of a later pointer with nulls in a column the first pointer's rows declare not null."""
AB_KEY_MISSING = (
    "The rows of pointer `{pointer}` have no column `{column}`, which split= names; return the "
    "key columns with the predictions."
)
"""Rows without a key column ``split=`` names (ab_key_missing, phase ``validate``)."""
AB_KEY_TYPE = (
    "Column `{column}` of the rows of pointer `{pointer}` is {type}; split= reads keys of "
    "integers, strings, dates or UUIDs: cast the column, or split by another."
)
"""A key column of another type (ab_key_type, phase ``validate``)."""
AB_KEY_NULL = (
    "Column `{column}` of the rows of pointer `{pointer}` holds a null; every row needs a key "
    "to get an arm: drop those rows or fill the key."
)
"""A key column with a null (ab_key_null, phase ``validate``)."""

KEYS_UNWRITABLE = (
    "counting the A/B groups' entities failed: their keys could not be written to or read from "
    "the task's directory ({reason}); the run is tried again"
)
"""A split run's key files that cannot be written or read (phase ``upload``, retried)."""
KEYS_NO_SPACE = (
    "counting the A/B groups' entities failed: the task's directory has no room for their keys "
    "({reason}); free space on the worker, then the run is tried again"
)
"""The same, for a full disk or quota (``ENOSPC``, ``EDQUOT``)."""


def _keys_unwritable(exc: OSError) -> Failure:
    """Word the failure of a split run's key files by its cause.

    Parameters
    ----------
    exc
        The error writing or reading them.

    Returns
    -------
    Failure
        Of phase ``upload``, which is retried: `KEYS_NO_SPACE` for a full disk or quota, else
        `KEYS_UNWRITABLE`, each with the error's reason.
    """
    reason = str(exc) or type(exc).__name__
    template = KEYS_NO_SPACE if exc.errno in (errno.ENOSPC, errno.EDQUOT) else KEYS_UNWRITABLE
    return Failure("upload", KeysUnwritable(template.format(reason=reason)))


_ARM_CACHE = 100_000
"""How many keys' arms `_AbTally` remembers before it forgets them all: a cache, so a batched
run's memory does not grow with the arms of every key it has seen."""


_KEYS_IN_MEMORY = 1_000_000
"""How many distinct acted keys `_AbTally` holds in memory, every arm together, before it writes
them to its files: past it, a split run's memory does not grow with the table (#1060)."""

_KEY_PARTS = 64
"""How many files each arm's keys are spread over by their hash; the count reads one at a time,
so it holds about a 64th of an arm's distinct keys at once."""


class KeysUnwritable(Exception):
    """The key files of a split run's count could not be written or read (a full disk, say).

    Reported at phase ``upload``, before anything is committed, and retried.
    """


class _AbTally:
    """Assign rows to the arms of a split's test, and count the acted-on rows of each arm.

    A key's arm is remembered while the cache holds fewer than `_ARM_CACHE` keys, so the calls
    and horizons of one batch hash it once. The distinct keys acted on in each arm are counted
    exactly, each entity once, whatever batch it comes in: up to `_KEYS_IN_MEMORY` of them are
    held in memory, and past that they are written to files in a private directory of its own
    under `directory`, `_KEY_PARTS` per arm by the key's hash. A file that holds
    more than twice the distinct keys it had when last compacted is compacted again, so the
    files grow with the distinct keys, not the rows; the count reads one file at a time, line
    by line. As a context manager it removes those files when it ends; the count is taken
    before (`record`), and cannot be taken after.

    Parameters
    ----------
    split
        The test.
    directory
        Where to make the directory of key files: the task's own directory.
    """

    def __init__(self, split: SplitRead, directory: Path) -> None:
        self.split = split
        self._arm: dict[tuple[object, ...], str] = {}
        arms = sorted({*split.arms, split.default})
        self._held: dict[str, set[tuple[object, ...]]] = {arm: set() for arm in arms}
        self._holding = 0
        self._rows: dict[str, int] = dict.fromkeys(arms, 0)
        self._directory = directory
        self._files: Path | None = None
        # Per file: the lines in it, and its distinct keys when it was last compacted.
        self._lines: dict[tuple[str, int], int] = {}
        self._compacted: dict[tuple[str, int], int] = {}
        self._closed = False

    def __enter__(self) -> _AbTally:
        """Start the run's count.

        Returns
        -------
        _AbTally
            Itself.
        """
        return self

    def __exit__(self, *exc: object) -> None:
        """Remove the key files, whatever ended the run (`close`).

        Parameters
        ----------
        *exc
            The exception, if any; not suppressed.
        """
        self.close()

    def close(self) -> None:
        """Remove the directory of key files, if one was made; the count is over.

        A stop meanwhile is held back, so a failure that led here stays the run's.
        """
        self._closed = True
        if self._files is not None:
            with _stop_held():
                shutil.rmtree(self._files, ignore_errors=True)
            self._files = None

    def _part(self, files: Path, arm: str, part: int) -> Path:
        """Name one file of an arm's keys.

        Parameters
        ----------
        files
            The directory of key files.
        arm
            The arm.
        part
            The file's number, below `_KEY_PARTS`.

        Returns
        -------
        Path
            The file.
        """
        return files / f"{sorted(self._held).index(arm)}-{part}"

    @staticmethod
    def _distinct(path: Path) -> set[bytes]:
        """Read one file's distinct keys, a line at a time.

        Parameters
        ----------
        path
            The file.

        Returns
        -------
        set of bytes
            Its lines, each once.
        """
        with path.open("rb") as file:
            return set(file)

    def _write(self) -> Path:
        """Move the keys held in memory to the files, made private on first use.

        Returns
        -------
        Path
            The directory of key files.

        Raises
        ------
        Failure
            Of phase ``upload`` (`KeysUnwritable`), when a file cannot be made or written.
        """
        try:
            files = self._files
            if files is None:
                # Mode 0700, in the task's own directory.
                files = self._files = Path(tempfile.mkdtemp(prefix="ab-keys-", dir=self._directory))
            for arm, keys in self._held.items():
                parts: dict[int, list[bytes]] = {}
                for key in keys:
                    # The repr of an integer, a text, a date or a UUID tuple is one line that
                    # tells them apart (1 and "1" too), and Python reads back no other way.
                    line = repr(key).encode("utf-8") + b"\n"
                    parts.setdefault(zlib.crc32(line) % _KEY_PARTS, []).append(line)
                for part, lines in parts.items():
                    self._append(self._part(files, arm, part), (arm, part), lines)
                keys.clear()
        except OSError as exc:
            failure = _keys_unwritable(exc)
            raise failure from exc
        self._holding = 0
        return files

    def _append(self, path: Path, which: tuple[str, int], lines: list[bytes]) -> None:
        """Add keys to one file, compacting it once it holds too many repeats.

        Parameters
        ----------
        path
            The file.
        which
            Its arm and number.
        lines
            The keys' lines; distinct among themselves.
        """
        with path.open("ab") as file:
            file.writelines(lines)
        written = self._lines.get(which, 0) + len(lines)
        if written > 2 * self._compacted.get(which, 0) + 2:
            distinct = self._distinct(path)
            with path.open("wb") as file:
                file.writelines(distinct)
            written = len(distinct)
            self._compacted[which] = written
        self._lines[which] = written

    def _entities(self, arm: str, files: Path | None) -> int:
        """Count the distinct keys acted on in one arm.

        Parameters
        ----------
        arm
            The arm.
        files
            The directory of key files, once there is one; the held keys are in them.

        Returns
        -------
        int
            How many, from memory, or from its files one at a time.
        """
        if files is None:
            return len(self._held[arm])
        count = 0
        for part in range(_KEY_PARTS):
            path = self._part(files, arm, part)
            if path.exists():
                count += len(self._distinct(path))
        return count

    def arms(self, arrow: pa.Table, pointer: str) -> list[str]:
        """Assign each row of one call to its arm, and count the rows it acts on.

        Parameters
        ----------
        arrow
            The call's rows, converted.
        pointer
            The call's pointer: its rows in its own arm are acted on.

        Returns
        -------
        list of str
            Each row's arm.

        Raises
        ------
        InvalidResult
            For a key column the rows do not have (`AB_KEY_MISSING`), of another type than
            integer, string, date or UUID (`AB_KEY_TYPE`), or with a null (`AB_KEY_NULL`).
        """
        for column in self.split.key:
            said = {"pointer": shown(pointer), "column": shown(column)}
            if column not in arrow.column_names:
                raise InvalidResult(AB_KEY_MISSING.format(**said))
            field = arrow.schema.field(column)
            kind = field.type
            if not (
                pa.types.is_integer(kind)
                or pa.types.is_string(kind)
                or pa.types.is_large_string(kind)
                or pa.types.is_date(kind)
                or isinstance(kind, pa.UuidType)
            ):
                raise InvalidResult(AB_KEY_TYPE.format(**said, type=_type_name(field)))
            if arrow.column(column).null_count:
                raise InvalidResult(AB_KEY_NULL.format(**said))
        keys = list(zip(*(arrow.column(c).to_pylist() for c in self.split.key), strict=True))
        found: list[str] = []
        for key in keys:
            arm = self._arm.get(key)
            if arm is None:
                if len(self._arm) >= _ARM_CACHE:
                    self._arm.clear()
                bucket = _ab.bucket(self.split.salt_model, self.split.test, key)
                arm = self._arm[key] = _ab.arm_of(bucket, self.split.arms, self.split.default)
            found.append(arm)
            if arm == pointer:
                held = self._held[arm]
                before = len(held)
                held.add(key)
                self._holding += len(held) - before
                self._rows[arm] += 1
                if self._holding > _KEYS_IN_MEMORY:
                    self._write()
        return found

    def record(self) -> dict[str, object]:
        """Report the sizes of the arms, for the result record.

        Returns
        -------
        dict
            ``{"test", "arms": [{"arm", "entities", "rows"}, ...]}``, every arm (the default
            one too) in name order: the distinct keys and the rows acted on in it.

        Raises
        ------
        Failure
            Of phase ``upload`` (`KeysUnwritable`), when the key files cannot be written or read.
        RuntimeError
            Once the tally is closed: its files, and so its count, are gone.
        """
        if self._closed:
            raise RuntimeError("the count of a closed tally is gone with its files")
        files = None if self._files is None else self._write()
        try:
            arms = [
                {"arm": arm, "entities": self._entities(arm, files), "rows": self._rows[arm]}
                for arm in self._rows
            ]
        except OSError as exc:
            failure = _keys_unwritable(exc)
            raise failure from exc
        return {"test": self.split.test, "arms": arms}


def _tally(description: TaskDescription) -> _AbTally | None:
    """Start counting a split run's arms.

    Parameters
    ----------
    description
        The task description.

    Returns
    -------
    _AbTally or None
        For the model input the rows come from, when it splits by a test, writing its keys
        past `_KEYS_IN_MEMORY` under the task's own directory (`work_dir`); `None` otherwise.
    """
    predictions = description.predictions
    split = None if predictions is None else description.split.get(predictions.model)
    return None if split is None else _AbTally(split, Path(description.work_dir))


def _sized(record: dict[str, object], sizes: dict[str, object] | None) -> dict[str, object]:
    """Add the arms' sizes to a result record that wrote rows.

    Parameters
    ----------
    record
        The ``succeeded`` record.
    sizes
        The run's arms' sizes (`_AbTally.record`), taken before the commit; `None` for a run
        that splits by no test.

    Returns
    -------
    dict
        `record`, with ``ab_sizes`` when the run split and committed a snapshot.
    """
    if sizes is None or record.get("snapshot_id") is None:
        return record
    return {**record, "ab_sizes": sizes}


@dataclass(frozen=True)
class _Call:
    """One call of a scoring function.

    Parameters
    ----------
    pointer
        The pointer that named the version; `None` for a model input without pointers.
    version
        The model version.
    act
        Whether its rows are acted on.
    """

    pointer: str | None
    version: int
    act: bool


def _calls(description: TaskDescription, predictions: PredictionsRead) -> list[_Call]:
    """List the calls of a function whose rows get Lakana's columns: one per pointer.

    Parameters
    ----------
    description
        The task description.
    predictions
        Its `predictions`.

    Returns
    -------
    list of _Call
        The acted-on pointer's first, then the shadows; one call of the input's version for a
        model input without pointers.
    """
    pointed = description.models.get(predictions.model)
    if not pointed:
        return [_Call(None, description.input_versions[predictions.model], True)]
    return [_Call(named.pointer, named.version, named.act) for named in pointed]


def _per_call(description: TaskDescription) -> frozenset[str]:
    """Name the parameters read once per call rather than once per task.

    Parameters
    ----------
    description
        The task description.

    Returns
    -------
    frozenset of str
        With `predictions`: the model input the rows come from, its scoring sets, and the
        input read in batches (whose parts are read once); empty otherwise.
    """
    predictions = description.predictions
    if predictions is None:
        return frozenset()
    scoring = {p for p, read in description.scoring_sets.items() if read.model == predictions.model}
    return frozenset({predictions.model, *scoring, *description.batched})


def _call_values(
    function: Callable[..., object],
    client: Client,
    description: TaskDescription,
    workspace: Workspace,
    decimals: str,
    call: _Call,
    shared: dict[str, object],
    per_call: frozenset[str],
    loaded: dict[int, Model],
) -> dict[str, object]:
    """Read the arguments of one call: the shared ones, and its version's model and reads.

    Parameters
    ----------
    function
        The asset's function, which may take ``ctx``.
    client
        The SDK client holding the task's token.
    description
        The task description.
    workspace
        The attempt's directories.
    decimals
        ``float`` or ``exact``.
    call
        The call.
    shared
        The arguments every call gets.
    per_call
        The parameters read for each call (`_per_call`).
    loaded
        Each model version loaded so far: two pointers that name one version load it once,
        and each call gets its own `Model` saying its pointer.

    Returns
    -------
    dict
        The call's arguments.

    Raises
    ------
    Failure
        Of phase ``inputs`` when a read fails.
    """
    predictions = cast("PredictionsRead", description.predictions)
    values = dict(shared)
    many = (
        predictions.model in description.models
        and len({named.version for named in description.models[predictions.model]}) > 1
    )
    for parameter, name in [(p, n) for p, n in description.inputs.items() if p in per_call]:
        with _Phase("inputs"):
            if parameter == predictions.model:
                if call.version not in loaded:
                    loaded[call.version] = _load_model_input(
                        client,
                        description,
                        workspace,
                        parameter,
                        name,
                        version=call.version if many else None,
                    )
                model = copy.copy(loaded[call.version])
                model.pointer = call.pointer
                values[parameter] = model
            else:
                values[parameter] = _read_input(client, description, parameter, name, decimals)
    for parameter, read in [(p, r) for p, r in description.scoring_sets.items() if p in per_call]:
        with _Phase("inputs"):
            values[parameter] = _read_scoring_set(
                client,
                description,
                parameter,
                decimals,
                version=call.version if read.versions else None,
            )
    if _takes_context(function, description):
        values["ctx"] = AssetContext(description.watermark, description.run)
    return values


def _with_columns(
    arrow: pa.Table,
    call: _Call,
    predictions: PredictionsRead,
    tally: _AbTally | None = None,
) -> pa.Table:
    """Add Lakana's columns to the rows of one call.

    Parameters
    ----------
    arrow
        The rows, converted.
    call
        The call they came from.
    predictions
        Which columns to add, and their names.
    tally
        The run's A/B test, when the rows' model input splits by one: each row gets its
        entity's arm and is acted on when the call's pointer is that arm.

    Returns
    -------
    pa.Table
        The rows with the columns, in the order version, pointer, act, scoring time, test,
        group: the version as ``int32``, the pointer as a string (null without one), act as a
        boolean, the scoring time as a timestamp in UTC, and the test and the arm as strings
        (null without a test).

    Raises
    ------
    InvalidResult
        For a returned column named like one of them (`PREDICTION_COLUMN_CLASH`), and the
        refusals of `_AbTally.arms`.
    """
    # DuckDB folds names to one case: `ACT` would stand for Lakana's `act` in every query.
    returned = {name.casefold(): name for name in arrow.column_names}
    for role, column in predictions.columns.items():
        if column.casefold() in returned:
            raise InvalidResult(
                PREDICTION_COLUMN_CLASH.format(column=shown(returned[column.casefold()]), role=role)
            )
    rows = arrow.num_rows
    if tally is not None and call.pointer is not None:
        arms: list[str | None] = list(tally.arms(arrow, call.pointer))
        acts = [arm == call.pointer for arm in arms]
        test: str | None = tally.split.test
    else:
        arms, acts, test = [None] * rows, [call.act] * rows, None
    added = {
        "version": pa.array([call.version] * rows, pa.int32()),
        "pointer": pa.array([call.pointer] * rows, pa.string()),
        "act": pa.array(acts, pa.bool_()),
        "scored_at": pa.array([predictions.scored_at] * rows, pa.timestamp("us", tz="UTC")),
        "test": pa.array([test] * rows, pa.string()),
        "group": pa.array(arms, pa.string()),
    }
    for role in ("version", "pointer", "act", "scored_at", "test", "group"):
        if role in predictions.columns:
            arrow = arrow.append_column(predictions.columns[role], added[role])
    return arrow


def _scored_frames(
    function: Callable[..., object],
    description: TaskDescription,
    calls: list[_Call],
    values_of: Callable[[_Call], dict[str, object]],
    tally: _AbTally | None = None,
) -> list[tuple[_Call, pa.Table]]:
    """Call the function once per pointer and add Lakana's columns to each result.

    Each call's arguments are read just before it and let go after it, and its result is
    converted at once: at any time the task holds one pointer's scoring set, besides the rows
    converted so far (#1022).

    Parameters
    ----------
    function
        The asset's function.
    description
        The task description, with `predictions`.
    calls
        The calls (`_calls`).
    values_of
        Reads one call's arguments (`_call_values`).
    tally
        The run's A/B test, when it splits by one.

    Returns
    -------
    list
        Each call that has rows with its rows; the first call with its (empty) rows when none
        has any.

    Raises
    ------
    Failure
        Of phase ``function`` for the function's own error, ``validate`` for a result that
        cannot be written.
    """
    predictions = cast("PredictionsRead", description.predictions)
    scored: list[tuple[_Call, pa.Table]] = []
    # A call without rows adds none, whatever its columns; the first call's stand for all when
    # no call has any. Kept unconverted, as it is only converted then.
    empty: tuple[_Call, object] | None = None
    for call in calls:
        values = values_of(call)
        with _UserCode(values):
            result = function(**values)
        del values
        if _row_count(result) == 0:
            empty = empty or (call, result)
            continue
        scored.append(_scored_frame(description, predictions, call, result, tally))
        del result
    if not scored and empty is not None:
        scored.append(_scored_frame(description, predictions, *empty, tally))
    return scored


def _scored_frame(
    description: TaskDescription,
    predictions: PredictionsRead,
    call: _Call,
    result: object,
    tally: _AbTally | None,
) -> tuple[_Call, pa.Table]:
    """Convert one call's result and add Lakana's columns to it.

    Parameters
    ----------
    description
        The task description.
    predictions
        Its `predictions`.
    call
        The call.
    result
        What the function returned.
    tally
        The run's A/B test, when it splits by one.

    Returns
    -------
    tuple
        The call with its rows.

    Raises
    ------
    Failure
        Of phase ``validate`` for a result that cannot be written.
    """
    with _Phase("validate"):
        arrow = _to_arrow(result, columns_optional=description.write != "replace")
        return call, _with_columns(arrow, call, predictions, tally)


def _row_count(value: object) -> int | None:
    """Count the rows of what a function returned or yielded, without converting it.

    Parameters
    ----------
    value
        The value.

    Returns
    -------
    int or None
        The rows of a `pyarrow.Table` or a `polars.DataFrame`; `None` for anything else, which
        the conversion refuses in words.
    """
    if isinstance(value, pa.Table):
        return value.num_rows
    height = getattr(value, "height", None)
    return height if isinstance(height, int) else None


def _schema_difference(arrow: pa.Table, first: pa.Schema) -> str | None:
    """Say how a table's columns differ from a schema, in the table's terms.

    Parameters
    ----------
    arrow
        The table.
    first
        The schema it must have.

    Returns
    -------
    str or None
        The first difference; `None` when the names and the types are the same.
    """
    if arrow.schema.names != first.names:
        return f"its columns are {_listed(arrow.schema.names)}, not {_listed(first.names)}"
    for column, expected in zip(arrow.schema, first, strict=True):
        if column.type != expected.type and _type_name(column) != _type_name(expected):
            return (
                f"column `{shown(column.name)}` is {_type_name(column)}, not {_type_name(expected)}"
            )
    return None


def _null_column(arrow: pa.Table, first: pa.Schema) -> str | None:
    """Name a column with nulls that a schema of the same columns declares not null.

    Parameters
    ----------
    arrow
        The table, with the schema's columns in its order.
    first
        The schema.

    Returns
    -------
    str or None
        The first such column, as shown in messages; `None` when there is none.
    """
    return next(
        (
            shown(expected.name)
            for values, expected in zip(arrow.columns, first, strict=True)
            if not expected.nullable and values.null_count
        ),
        None,
    )


def _stacked(scored: list[tuple[_Call, pa.Table]], description: TaskDescription) -> pa.Table:
    """Stack the rows of every call into one table.

    Parameters
    ----------
    scored
        Each call with its rows (`_scored_frames`), at least one.
    description
        The task description.

    Returns
    -------
    pa.Table
        The rows, in call order.

    Raises
    ------
    InvalidResult
        For rows of a pointer whose columns are not those of the first pointer with rows
        (`POINTER_SCHEMAS`).
    """
    (first_call, first), *others = scored
    stacked = [first]
    for call, arrow in others:
        difference = _schema_difference(arrow, first.schema)
        column = None if difference is not None else _null_column(arrow, first.schema)
        if column is not None:
            raise InvalidResult(
                POINTER_NULLS.format(other=call.pointer, first=first_call.pointer, column=column)
            )
        if difference is None and not arrow.schema.equals(first.schema):
            try:
                arrow = arrow.cast(first.schema)
            except (ValueError, pa.ArrowException) as exc:
                difference = str(exc)
        if difference is not None:
            raise InvalidResult(
                POINTER_SCHEMAS.format(
                    first=first_call.pointer, other=call.pointer, difference=difference
                )
            )
        stacked.append(arrow)
    return pa.concat_tables(stacked)


def _scored_batches(
    function: Callable[..., object],
    description: TaskDescription,
    calls: list[_Call],
    values_of: Callable[[_Call], dict[str, object]],
    current: dict[str, object],
) -> Generator[tuple[_Call, object]]:
    """Call the function once per pointer, as the upload asks for batches, and pass them on.

    The calls run one after another, each generator closed before the next call's arguments
    are read, so one pointer's scoring set is held at a time (#1022).

    Parameters
    ----------
    function
        The asset's function, which yields.
    description
        The task description.
    calls
        The calls (`_calls`).
    values_of
        Reads one call's arguments (`_call_values`), just before the call.
    current
        Holds the current call's arguments while it runs, for `_UserCode`; emptied once it
        ends. Left as it is when the call fails, so the failure is told by its own arguments.

    Yields
    ------
    tuple
        The call and one batch it yielded (or the one result it returned).
    """
    for call in calls:
        current.clear()
        current.update(values_of(call))
        result = function(**current)
        produced = result if inspect.isgenerator(result) else iter((result,))
        try:
            for value in produced:
                yield call, value
                # Sent by now: a batch may share the scoring set's buffers, which must go
                # before the next call's read.
                del value
        finally:
            if inspect.isgenerator(produced):
                produced.close()
        del result, produced
        current.clear()


def _type_name(field: pa.Field) -> str:
    """Name a column's type as the platform does (``long``, ``string``, ``timestamptz``).

    Parameters
    ----------
    field
        A column of a converted batch.

    Returns
    -------
    str
        The type's name in the table's terms.
    """
    (described,) = schema_to_columns(pa.schema([field]))
    return str(described["type"])


def _listed(names: list[str]) -> str:
    """List column names for a message.

    Parameters
    ----------
    names
        The names.

    Returns
    -------
    str
        Each in backticks, separated by commas; ``none`` for no column.
    """
    return ", ".join(f"`{shown(name)}`" for name in names) or "none"


def _batch_to_arrow(value: object, first: pa.Schema | None, number: int) -> pa.Table:
    """Validate one yielded batch and convert it to the columns of batch 0.

    Parameters
    ----------
    value
        What the function yielded.
    first
        Batch 0's converted schema; `None` for batch 0 itself.
    number
        The batch's number, from 0.

    Returns
    -------
    pa.Table
        The rows, with types the platform accepts; a later batch has exactly batch 0's schema:
        a column of type ``null`` (every value missing) takes batch 0's type of it.

    Raises
    ------
    InvalidResult
        For what `_to_arrow` refuses (batch 0's column without a type included), and for a
        later batch with other column names, another column order, a column of another type
        than batch 0, or nulls in a column batch 0 declared not null (`BATCH_SCHEMA_CHANGED`).
    """
    if first is None:
        return _to_arrow(value, where="batch 0")
    if isinstance(value, pa.RecordBatchReader):
        raise InvalidResult(_READER)
    raw = value if isinstance(value, pa.Table) else _polars_to_arrow(value, columns_optional=True)
    if raw.schema.names != first.names:
        difference = _schema_difference(raw, first)
        raise InvalidResult(BATCH_SCHEMA_CHANGED.format(number=number, difference=difference))
    arrow = _storable(_typed(raw, f"batch {number}", first))
    difference = _schema_difference(arrow, first)
    column = None if difference is not None else _null_column(arrow, first)
    if column is not None:
        raise InvalidResult(BATCH_NULLS.format(number=number, column=column))
    if difference is None and not arrow.schema.equals(first):
        try:
            # The same types in the table's terms (`string` and `large_string`), or only another
            # nullability: the upload takes each part with part 0's schema.
            arrow = arrow.cast(first)
        except (ValueError, pa.ArrowException) as exc:
            difference = str(exc)
    if difference is not None:
        raise InvalidResult(BATCH_SCHEMA_CHANGED.format(number=number, difference=difference))
    return arrow


def _begin_upload(client: Client, description: TaskDescription) -> TableUpload:
    """Begin the staged upload that a generator's batches are sent through.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.

    Returns
    -------
    TableUpload
        The open upload: an append to a table that exists, otherwise a replace, which also
        creates the table on the first run of an append.
    """
    sources = _sources(description)
    appends = description.write == "append" and _table_exists(description)
    return client.tables.begin_upload(
        description.environment,
        description.table,
        write="append" if appends else "replace",
        # Never on the first run of an append: deploy allows the option only on a replace.
        evolve_schema=description.evolve_schema and description.write == "replace",
        expected_snapshot_id=description.expected_snapshot_id,
        sources=sorted(sources),
        source_versions={n: v for n, v in sources.items() if v is not None},
    )


def _refused(description: TaskDescription) -> contextlib.AbstractContextManager[None]:
    """Turn the server's refusal of the rows into `UploadRefused`, worded for the asset.

    Parameters
    ----------
    description
        The task description.

    Returns
    -------
    contextlib.AbstractContextManager
        A context in which a `ValidationError` becomes `UploadRefused`.
    """

    @contextlib.contextmanager
    def refused() -> Generator[None]:
        """Translate a `ValidationError` raised inside the block.

        Yields
        ------
        None
            Nothing; the block runs.

        Raises
        ------
        UploadRefused
            For a `ValidationError` of the server.
        """
        try:
            yield
        except ValidationError as exc:
            raise UploadRefused(_upload_message(exc, description.table, description.write)) from exc

    return refused()


def _upload_batches(
    client: Client,
    description: TaskDescription,
    result: object,
    values: dict[str, object],
    *,
    predicted: bool = False,
    tally: _AbTally | None = None,
) -> dict[str, object]:
    """Send each batch the function yields, as it comes, and commit them as one snapshot.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description: a replace or an append whose function yields.
    result
        What the function returned: a generator, or one DataFrame (one batch).
    values
        The function's arguments, so that a batched input's failure reads as phase ``inputs``.
    predicted
        Whether `result` yields ``(call, batch)`` pairs of a function called once per pointer
        (`_scored_batches`): each batch gets Lakana's columns, a batch of a later pointer
        without rows is left out, and one whose columns differ names both pointers.
    tally
        The run's A/B test, when `predicted` rows split by one; it counts across batches.

    Returns
    -------
    dict
        The ``succeeded`` record: the commit's snapshot and rows, or no snapshot and ``rows`` 0
        for an append with no rows on a table that exists (the upload is withdrawn); with
        ``ab_sizes`` from `tally`, counted before the commit, when it committed.

    Raises
    ------
    Failure
        Of the phase a failure came from: ``function`` for the generator's own error,
        ``inputs`` for a batched input's, ``validate`` for a batch that is refused (or none at
        all, `NO_BATCHES`), ``upload`` for the server's. The upload is withdrawn first, as
        best it can be; nothing is committed.
    InvalidResult
        Raised when the generator yielded no batches and wrapped in a `Failure` of phase
        ``validate``.
    """
    batches: Iterator[object] = result if inspect.isgenerator(result) else iter((result,))
    upload: TableUpload | None = None
    try:
        with _Phase("upload"), _refused(description):
            upload = _begin_upload(client, description)
        first: pa.Schema | None = None
        first_call: _Call | None = None
        rows = number = 0
        columnless = False
        while True:
            # The batch sent last may share a call's scoring set's buffers: let go of it before
            # `next` reads the next call's (`_scored_batches`).
            value = converted = arrow = None
            with _UserCode(values):
                value = next(batches, _NO_BATCH)
            if value is _NO_BATCH:
                break
            with _Phase("validate"):
                call: _Call | None = None
                if predicted:
                    call, value = cast("tuple[_Call, object]", value)
                    if first is not None and _row_count(value) == 0:
                        continue
                if _columnless(value):
                    # It has no rows either: on an append it is nothing new, as a returned
                    # DataFrame without columns is.
                    if description.write != "append":
                        raise InvalidResult(BATCH_NO_COLUMNS.format(number=number))
                    columnless = True
                    continue
                if call is not None:
                    converted = _with_columns(
                        _to_arrow(
                            value, columns_optional=True, where=f"batch {number}", first=first
                        ),
                        call,
                        cast("PredictionsRead", description.predictions),
                        tally,
                    )
                    if first is not None and first_call is not None and call != first_call:
                        difference = _schema_difference(converted, first)
                        if difference is not None:
                            raise InvalidResult(
                                POINTER_SCHEMAS.format(
                                    first=first_call.pointer,
                                    other=call.pointer,
                                    difference=difference,
                                )
                            )
                        column = _null_column(converted, first)
                        if column is not None:
                            raise InvalidResult(
                                POINTER_NULLS.format(
                                    other=call.pointer, first=first_call.pointer, column=column
                                )
                            )
                    first_call = call if first_call is None else first_call
                    value = converted
                arrow = _batch_to_arrow(value, first, number)
                if first is None and description.watermark_column is not None:
                    _check_watermark_column(arrow, description.watermark_column)
            with _Phase("upload"), _refused(description):
                upload.add(arrow)
            first = arrow.schema if first is None else first
            rows += arrow.num_rows
            number += 1
        if rows == 0 and description.write == "append" and _table_exists(description):
            # Nothing new since the last run: the table stays as it is.
            _abort(upload)
            return {"status": "succeeded", "snapshot_id": None, "rows": 0}
        if number == 0:
            with _Phase("validate"):
                refusal = NOTHING_YIELDED if columnless else NO_BATCHES
                raise InvalidResult(refusal.format(table=description.table))
        # The count reads the key files: before the commit, so its failure writes nothing.
        with _Phase("upload"):
            sizes = None if tally is None else tally.record()
        with _Phase("upload"), _refused(description), _stop_held():
            _raise_if_stopped()
            written = upload.commit()
            _decide()
    except BaseException:
        if upload is not None:
            _abort(upload)
        raise
    finally:
        if inspect.isgenerator(batches):
            with contextlib.suppress(Exception):  # its own cleanup must not hide the outcome
                batches.close()
    done = {"status": "succeeded", "snapshot_id": written.snapshot_id, "rows": written.rows}
    return _sized(done, sizes)


_NO_BATCH = object()
"""What `next` gives once the generator is done."""


def _columnless(value: object) -> bool:
    """Say whether a yielded batch is a DataFrame or a table without columns.

    Parameters
    ----------
    value
        What the function yielded.

    Returns
    -------
    bool
        True for a `pyarrow.Table` or a `polars.DataFrame` with no column.
    """
    if isinstance(value, pa.Table):
        return value.num_columns == 0
    import polars as pl  # lazy: the SDK works without the assets extra

    return isinstance(value, pl.DataFrame) and value.width == 0


def _abort(upload: TableUpload) -> None:
    """Withdraw an upload, as best it can be: one that cannot be withdrawn expires.

    A stop that arrives meanwhile waits until the withdrawal is done, and the failure that
    led here stays the run's.

    Parameters
    ----------
    upload
        The upload.
    """
    with _stop_held(), contextlib.suppress(LakanaError):
        upload.abort()


def _table_exists(description: TaskDescription) -> bool:
    """Say whether the asset's table existed when the worker read it.

    Parameters
    ----------
    description
        The task description.

    Returns
    -------
    bool
        True when the worker read a snapshot, or said the table exists without one.
    """
    return description.table_exists or description.expected_snapshot_id != "none"


def _takes_context(function: Callable[..., object], description: TaskDescription) -> bool:
    """Say whether the function gets an `AssetContext` as its parameter ``ctx``.

    Parameters
    ----------
    function
        The asset function.
    description
        The task description.

    Returns
    -------
    bool
        Whether it has a parameter ``ctx`` that can be passed by keyword, and the project
        version names no input so: one deployed before ``ctx`` was reserved keeps reading
        that input.
    """
    if "ctx" in description.inputs:
        return False
    try:
        parameter = inspect.signature(function).parameters.get("ctx")
    except (TypeError, ValueError):
        return False
    return parameter is not None and parameter.kind in (
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
        inspect.Parameter.KEYWORD_ONLY,
    )


def _files_read_record(description: TaskDescription, arrow: pa.Table) -> bytes | None:
    """Encode what this attempt's `files.read` calls read, for the upload that records it.

    Only an append or a merge whose watermark column is a timestamp sends one: the server prunes
    the record by that time, so a record under any other watermark would never shrink.

    Parameters
    ----------
    description
        The task description.
    arrow
        The checked result, which holds the watermark column.

    Returns
    -------
    bytes or None
        `lakana.context.files_read_payload`, or `None`.
    """
    column = description.watermark_column
    if description.write not in ("append", "merge") or column is None:
        return None
    if not pa.types.is_timestamp(arrow.schema.field(column).type):
        return None
    return context.files_read_payload()


def _upload(client: Client, description: TaskDescription, arrow: pa.Table) -> dict[str, object]:
    """Write the result to the asset's table, with the record of the files it read if any.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    arrow
        The checked result.

    Returns
    -------
    dict
        What `_write_result` returns.
    """
    with _stop_held(), _sending_files_read(_files_read_record(description, arrow)):
        _raise_if_stopped()
        written = _write_result(client, description, arrow)
        _decide()
    return written


def _write_result(
    client: Client, description: TaskDescription, arrow: pa.Table
) -> dict[str, object]:
    """Write the result to the asset's table as its write mode says.

    Parameters
    ----------
    client
        The SDK client holding the task's token.
    description
        The task description.
    arrow
        The checked result.

    Returns
    -------
    dict
        The ``succeeded`` record of a table asset; a merge's rows are those it inserted and
        updated, a history write's the versions it opened and closed.

    Raises
    ------
    UploadRefused
        If the server refuses the rows (`ValidationError`).
    """
    sources = _sources(description)
    lineage: dict[str, Any] = {
        "sources": sorted(sources),
        "source_versions": {n: v for n, v in sources.items() if v is not None},
    }
    expected = description.expected_snapshot_id
    try:
        if description.write == "history":
            kept = client.tables.history(
                description.environment,
                description.table,
                arrow,
                key=list(description.key),
                valid_from=description.valid_from,
                close_missing=description.close_missing,
                expected_snapshot_id=expected,
                **lineage,
            )
            rows = kept.versions_opened + kept.versions_closed + kept.versions_filled
            return {"status": "succeeded", "snapshot_id": kept.snapshot_id, "rows": rows}
        if description.write == "merge":
            merged = client.tables.merge(
                description.environment,
                description.table,
                arrow,
                key=list(description.key),
                expected_snapshot_id=expected,
                **lineage,
            )
            rows = merged.rows_inserted + merged.rows_updated
            return {"status": "succeeded", "snapshot_id": merged.snapshot_id, "rows": rows}
        if description.write == "append" and _table_exists(description):
            appended = client.tables.append(
                description.environment,
                description.table,
                arrow,
                expected_snapshot_id=expected,
                **lineage,
            )
            return {
                "status": "succeeded",
                "snapshot_id": appended.snapshot_id,
                "rows": appended.rows,
            }
        # A replace, and the first run of an append, which creates the table.
        written = client.tables.replace(
            description.environment,
            description.table,
            arrow,
            # Never on the first run of an append: deploy allows the option only on a replace.
            evolve_schema=description.evolve_schema and description.write == "replace",
            expected_snapshot_id=expected,
            **lineage,
        )
    except ValidationError as exc:
        raise UploadRefused(_upload_message(exc, description.table, description.write)) from exc
    return {"status": "succeeded", "snapshot_id": written.snapshot_id, "rows": written.rows}


_CONTROL_ESCAPES = {0x2028, 0x2029}


def _mask(text: str, token: str) -> str:
    """Replace every occurrence of the task token and of every value registered to hide.

    Every occurrence of every value is a span, overlapping ones included; spans that overlap or
    touch are joined and each joined span becomes one ``***`` (as the worker's redactor does),
    so no part of a value is left beside a mask.

    Parameters
    ----------
    text
        Any text the harness is about to write.
    token
        The task token; empty when the caller removed it already.

    Returns
    -------
    str
        The masked text.
    """
    state = context._state
    hidden = {token, *(state.secrets if state is not None else ())} - {""}
    spans: list[tuple[int, int]] = []
    for value in hidden:
        at = text.find(value)
        while at >= 0:
            spans.append((at, at + len(value)))
            at = text.find(value, at + 1)
    if not spans:
        return text
    spans.sort()
    joined = [spans[0]]
    for start, end in spans[1:]:
        if start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    out, kept = [], 0
    for start, end in joined:
        out += [text[kept:start], "***"]
        kept = end
    out.append(text[kept:])
    return "".join(out)


def _clean(text: str) -> str:
    r"""Make text safe for a result record, a database column and a log line.

    Parameters
    ----------
    text
        Any text, possibly from user code.

    Returns
    -------
    str
        The text with every value registered to hide masked (`_mask`), then control
        characters (except newline and tab), surrogates, format characters (bidi overrides,
        zero-width; not the joiners) and the Unicode line and paragraph separators written as
        ``\xNN`` or ``\uNNNN``.
    """
    out = []
    for char in _mask(text, ""):
        code = ord(char)
        category = unicodedata.category(char)
        if (
            (category == "Cc" and char not in "\n\t")
            or (category == "Cf" and char not in "\u200c\u200d")
            or category == "Cs"
            or code in _CONTROL_ESCAPES
        ):
            out.append(f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}")
        else:
            out.append(char)
    return "".join(out)


def _stderr(text: str) -> None:
    """Write to stderr, ignoring a stream that user code closed or removed.

    Parameters
    ----------
    text
        What to write.
    """
    with contextlib.suppress(Exception):  # reporting must never fail the run
        sys.stderr.write(text)
        sys.stderr.flush()


def _write_record(path: str, record: dict[str, object]) -> bool:
    """Write the result record atomically, never through a link.

    The record goes to a new, unpredictably named file in the same directory
    (`mkstemp` opens with `O_CREAT | O_EXCL`, so an existing link is never
    followed) and is renamed over `path`, which replaces a link there rather
    than writing through it.

    The task's own figures (`lakana._usage.record_fields`: bytes read, peak memory) are added
    to every record, so the worker can store them whether the task succeeded or failed.

    Parameters
    ----------
    path
        `TaskDescription.result_path`.
    record
        The record.

    Returns
    -------
    bool
        `False` (after a message on stderr) if the file could not be written.
    """
    temporary = None
    try:
        descriptor, temporary = tempfile.mkstemp(
            dir=os.path.dirname(path) or ".", prefix=".result-", suffix=".tmp"
        )
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({**record, **_usage.record_fields()}, handle)
        os.replace(temporary, path)
    except OSError as exc:
        if temporary is not None:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
        _stderr(f"could not write the result record: {exc.strerror or type(exc).__name__}\n")
        return False
    return True


def _safe(read: Callable[[], str], default: str) -> str:
    """Read a text from user-controlled objects, which may raise anything.

    Parameters
    ----------
    read
        Produces the text.
    default
        Used when `read` raises.

    Returns
    -------
    str
        The text, or `default`.
    """
    try:
        return read()
    except BaseException:
        return default


def _refused_read(phase: str, cause: BaseException) -> bool:
    """Say whether the failure is the server refusing the run's principal the harness's own access.

    Parameters
    ----------
    phase
        Where the failure came from.
    cause
        The exception.

    Returns
    -------
    bool
        `True` for a read of an input (a table, a training set or an artifact version) that the
        query or artifact API refused (`PermissionDenied`, or a query that failed with the cause
        ``permission_denied``), and for the write of the result that the API refused
        (`PermissionDenied` in phase ``upload``); `False` for anything else, also a refusal the
        function's own code met.
    """
    if phase == "upload":
        return isinstance(cause, PermissionDenied)
    if phase != "inputs" or not isinstance(cause, InputError):
        return False
    origin = cause.__cause__
    return isinstance(origin, PermissionDenied) or (
        isinstance(origin, QueryFailed) and origin.cause == "permission_denied"
    )


def _failure_record(exc: BaseException, token: str) -> dict[str, object]:
    """Build the ``failed`` record for whatever ended the run.

    Parameters
    ----------
    exc
        A `Failure`, or anything raised outside the phases.
    token
        The task token, removed from every text with every value registered to hide
        (`_mask`).

    Returns
    -------
    dict
        The record; built field by field, so an exception whose ``str`` or
        class name raises still yields one. ``failure_connection`` is there only for an error
        of `lakana.ingest` that names its connection.
    """
    phase, cause = (exc.phase, exc.cause) if isinstance(exc, Failure) else ("load", exc)
    name = _safe(lambda: type(cause).__name__, "Exception")
    text = _safe(lambda: str(cause), "")
    if text and phase in _USER_CODE_PHASES and not isinstance(cause, (AssetLoadError, TaskStopped)):
        # `KeyError('score')` reads "'score'": an exception of the user's code needs its type.
        text = f"{name}: {text}"
    if isinstance(cause, MemoryError):
        text = f"{text or name}.{_TASK_MEMORY_HINT}"
    message = _clean(_mask(text or name, token))
    if phase == "function" and isinstance(cause, TypeError):
        # The advice must survive the bound on the message: cut the exception's text instead.
        room = MAX_ERROR_MESSAGE_CHARS - len(_TYPE_ERROR_HINT)
        if len(message) > room:
            message = message[: room - 1] + "…"
        message += _TYPE_ERROR_HINT
    record: dict[str, object] = {
        "status": "failed",
        "error_type": _clean(_mask(name, token)),
        "message": message[:MAX_ERROR_MESSAGE_CHARS],
        "retryable": _retryable(phase, cause),
        "phase": phase,
        "conflict": phase == "upload"
        and (
            isinstance(cause, Conflict)
            or (isinstance(cause, RateLimited) and cause.code == _UPLOADS_OPEN)
        ),
        "permission_denied": _refused_read(phase, cause),
    }
    try:
        connection = cause.connection if isinstance(cause, IngestError) else None
    except BaseException:
        connection = None
    if isinstance(connection, str):
        record["failure_connection"] = _clean(_mask(connection, token))
    return record


def main(stdin: TextIO | None = None, client_factory: Callable[..., Client] | None = None) -> int:
    """Run one asset as described on stdin.

    Parameters
    ----------
    stdin
        Where to read the task description; `sys.stdin` when `None`.
    client_factory
        Builds the SDK client from ``(url, token, timeout=...)``; `Client`
        when `None`.

    Returns
    -------
    int
        0 after a ``succeeded`` record, 1 after a failure (with a ``failed``
        record when it could be written), 2 when the description is unreadable.
    """
    global _stop_asked, _decided
    _stop_asked = _decided = False  # one run per process; a test runs several
    try:
        description = parse_description((stdin or sys.stdin).read())
    except ValueError as exc:
        _stderr(f"{exc}\n")
        return 2
    if description.parent_pid is not None and os.getppid() != description.parent_pid:
        _stderr("the worker that started this task is gone\n")
        return 1
    try:
        return _run_described(description, client_factory)
    finally:
        # Only now: the record and the trace are written, so what they hide was known then.
        context._set(None)
        _connections.clear()


def _run_described(
    description: TaskDescription, client_factory: Callable[..., Client] | None
) -> int:
    """Run the described asset and write its result record.

    Parameters
    ----------
    description
        The parsed task description.
    client_factory
        Builds the SDK client; `Client` when `None`.

    Returns
    -------
    int
        0 after a ``succeeded`` record, 1 after a failure.
    """
    token = description.token
    try:
        client = (client_factory or Client)(
            description.server_url, token, timeout=description.request_timeout_seconds
        )
        context._set(
            context._TaskState(
                client=client,
                environment=description.environment,
                asset=description.table,
                declared=frozenset(description.connections),
                connections=description.connections,
                recorded=description.recorded,
                record_horizon=description.record_horizon,
                recorded_connections=description.recorded_connections,
                target_watermark=description.watermark
                if isinstance(description.watermark, dt.datetime)
                else None,
            )
        )
        try:
            record = run_asset(description, client, Path.cwd())
        finally:
            with contextlib.suppress(Exception):  # must not mask the outcome
                client.close()
    except BaseException as exc:
        _write_record(description.result_path, _failure_record(exc, token))
        shown = exc.cause if isinstance(exc, Failure) else exc
        try:
            trace = "".join(traceback.format_exception(shown))
        except Exception:
            trace = _clean(_safe(lambda: type(shown).__name__, "Exception")) + "\n"
        _stderr(_mask(trace, token))
        return 1
    return 0 if _write_record(description.result_path, record) else 1


_PR_SET_PDEATHSIG = 1


def die_with_parent() -> None:
    """Ask the kernel to kill this process when the worker that started it dies (Linux).

    Without it a harness whose worker crashed would keep running until its
    token dies at the task's reclaim. Other platforms rely on exactly that.
    The signal fires when the *thread* that started this process exits, so
    the worker keeps that thread alive until the process is reaped. A worker that
    died before this call is caught by the `parent_pid` check in `main`.

    Raises
    ------
    SystemExit
        With status 1 if the kernel refuses the request.
    """
    if not sys.platform.startswith("linux"):
        return
    if ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL) != 0:
        _stderr("could not ask the kernel to end this process with its worker\n")
        raise SystemExit(1)


class TaskStopped(BaseException):
    """The worker stopped the task with ``SIGTERM``: a cancel, or the task's timeout.

    A `BaseException`, so that the asset's own ``except Exception`` does not swallow it; the
    upload in progress is withdrawn on the way out.
    """


def _stopped(signum: int, frame: object) -> None:
    """End the run at once, unless its write runs or is done; ignore a second ``SIGTERM``.

    The stop is remembered either way (`_stop_asked`), so code that caught it, or a stop held
    back during a commit, cannot carry the run on to another write. It takes no lock: it runs
    on the main thread between any two bytecodes, also where the main thread holds one.

    Parameters
    ----------
    signum
        The signal.
    frame
        The frame it interrupted.

    Raises
    ------
    TaskStopped
        Unless a write or a cleanup runs (`_stop_held`), or the run's write is done (`_decide`).
    """
    global _stop_asked
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    _stop_asked = True
    if _stop_holding or _decided:
        return  # a write or a cleanup runs and ends first, or the run has written already
    raise TaskStopped(STOPPED)


_stop_asked = False
"""True once a ``SIGTERM`` arrived: code that caught `TaskStopped` cannot carry the run on to a
write (`_raise_if_stopped`). A plain flag, not a `threading.Event`: the handler must take no
lock, and only the main thread, where Python runs it, reads or writes this."""


def _raise_if_stopped() -> None:
    """Refuse to write once the run was stopped, even if the asset's code caught the stop.

    Raises
    ------
    TaskStopped
        When a ``SIGTERM`` arrived.
    """
    if _stop_asked:
        raise TaskStopped(STOPPED)


_stop_holding = False
"""True while a write, a withdrawal or the key files' removal runs: the handler then remembers a
stop and returns. A plain flag, as `_stop_asked` is."""

_decided = False
"""True once the run's write is done, until the process ends: a stop during the cleanup or while
the record is written would report a failure for what is committed, and its retry would append the
rows again. A plain flag, as `_stop_asked` is."""


def _decide() -> None:
    """Let the write that just succeeded decide the run's outcome, whatever stop follows.

    Called before the stop is no longer held back (`_stop_held`), so none slips in between.
    """
    global _decided
    _decided = True


@contextlib.contextmanager
def _stop_held() -> Generator[None]:
    """Hold a ``SIGTERM`` back while a write, a withdrawal or a cleanup runs, and drop it.

    Once a commit began, its outcome is the run's: a stop meanwhile would withdraw an upload
    the server may be committing. A withdrawal runs to its end, and the failure that led to it
    stays the run's. A stop held back is remembered (`_stop_asked`), so nothing later writes.
    Python runs a signal's handler on the main thread whichever thread the signal reached, so
    the handler itself holds it back (`_stopped`).

    Yields
    ------
    None
        Nothing.
    """
    global _stop_holding
    held = _stop_holding
    _stop_holding = True
    try:
        yield
    finally:
        if not held:
            _stop_holding = False


def stop_on_sigterm() -> None:
    """End the run with `TaskStopped` when the worker sends ``SIGTERM``.

    Without it the process would die at once, leaving a batched upload's staged parts until a
    new claim or the hourly sweep removes them, and counting toward the principal's open
    uploads meanwhile. The worker sends ``SIGKILL`` after its kill grace anyway.
    """
    signal.signal(signal.SIGTERM, _stopped)


def run_cli() -> NoReturn:
    """Run `main` and end the process at once.

    A non-daemon thread the user's code left running would otherwise keep the
    process alive after the record is written and the table replaced, and the
    worker would report a timeout. The record and the streams are flushed
    first.
    """
    code = 1
    try:
        stop_on_sigterm()
        code = main()
    finally:
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(Exception):  # user code may have closed them
                stream.flush()
        os._exit(code)


if __name__ == "__main__":  # pragma: no cover -- exercised by `python -m lakana.runner`
    die_with_parent()
    run_cli()
