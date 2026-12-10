"""Descriptions of tables and columns: the project's text, an edit, and which one is shown.

A table or column has up to two texts. The *project* text comes from the asset header
(`description:` and `columns:`) and is written by a deploy, a rollback, or the creation of the
table by a run. An *edit* is set through the API and is shown instead. A deploy never writes an
edit; resetting an edit makes the project text show again. Labels (`label:` and
`column_labels`) are kept the same way, and the entry's translations are written through
`lakana_core.catalog.translations`.

The same writes carry the asset's model (`kind:`, `grain:`, `key:`, `references:`) onto the table,
through `lakana_core.catalog.model_metadata`.
"""

from __future__ import annotations

import enum
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, Literal

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from lakana_core.catalog.model_metadata import find_project_table, write_model_entry
from lakana_core.catalog.translations import lock_table, write_translations
from lakana_core.drift.queue import forget_references
from lakana_core.errors import ValidationError
from lakana_core.models import (
    ColumnDescription,
    EnvironmentDeployment,
    JobVersion,
    Table,
    TableType,
)
from lakana_core.projects.credential_scan import ScanRecord, text_key
from lakana_core.projects.credential_texts import TextHider, manifest_strings, stored_spans
from lakana_core.projects.drift import entry_drift, entry_drift_config, stored_drift
from lakana_core.projects.health import entry_effects
from lakana_core.projects.manifest import entry_translations, manifest_main_language
from lakana_core.projects.project_config import (
    FREE_TEXT_MESSAGE,
    MAX_DESCRIPTION_CHARS,
    MAX_LABEL_CHARS,
    checked_text,
)

MAX_DESCRIPTION_LENGTH = MAX_DESCRIPTION_CHARS
"""The most characters a description may have, for a table and for a column."""

DescriptionSource = Literal["project", "edited"]


class _Keep(enum.Enum):
    """The type of `KEEP`."""

    KEEP = "keep"


Keep = _Keep
"""The type of `KEEP`, for annotations outside this module: ``str | Keep | None``."""

KEEP: Final = _Keep.KEEP
"""Leave a text as it is: what an edit passes for a field it does not change."""


@dataclass(frozen=True)
class ShownDescription:
    """The description a reader sees, and where it came from.

    Parameters
    ----------
    text
        The description.
    source
        ``"edited"`` for a text set through the API, ``"project"`` for the asset header's.
    language
        The language of `text`; set by `catalog.texts.TextChooser`, `None` where nobody chose one.
    """

    text: str
    source: DescriptionSource
    language: str | None = None


def shown(project: str | None, edited: str | None) -> ShownDescription | None:
    """Choose the text a reader sees: the edit when there is one, else the project's.

    Parameters
    ----------
    project
        The project's text, if any.
    edited
        The edit, if any.

    Returns
    -------
    ShownDescription or None
        The text and its source, or `None` when there is neither.
    """
    if edited is not None:
        return ShownDescription(edited, "edited")
    if project is not None:
        return ShownDescription(project, "project")
    return None


def _checked(text: str | None, what: str, field: str, limit: int) -> str | None:
    """Apply a deploy's rules to an edit, and say what to do about a text that breaks one.

    The rules are `checked_text`'s, the very function a deploy runs on header and translation
    texts: not blank once stripped, at most `limit` characters once stripped, safe characters
    only, and for a label one line. A description's Windows and lone carriage-return line
    breaks become newlines first, as a header's do; a label's are refused.

    Parameters
    ----------
    text
        The new text, or `None` to reset the edit.
    what
        What is described, for the message (``"table silver.orders"``).
    field
        ``"description"`` or ``"label"``.
    limit
        The most characters the text may have once stripped.

    Returns
    -------
    str or None
        `text` without surrounding whitespace, as it is stored; `None` for a reset.

    Raises
    ------
    ValidationError
        With the cause and the next step.
    """
    if text is None:
        return None
    if field == "description":
        # A form or a file from Windows sends `\r\n`; a header never holds one (YAML and the
        # header reader normalise line breaks), so an edit is normalised the same way.
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    try:
        return checked_text(text, limit=limit, one_line=field == "label")
    except ValueError as problem:
        reason = str(problem)
    if reason == "must not be empty":
        message = (
            f"The {field} of {what} is blank. Write the {field}, or reset it to go back to the "
            "project's text (`lakana table describe --reset`, or send null)."
        )
    elif reason == "must be one line":
        message = (
            f"The {field} of {what} has more than one line; a label is one line. Put the longer "
            "text in the description."
        )
    elif reason == FREE_TEXT_MESSAGE:
        message = (
            f"The {field} of {what} {FREE_TEXT_MESSAGE}. Remove those characters (a carriage "
            "return or a line separator included) and send the text again."
        )
    else:
        message = (
            f"The {field} of {what} has {len(text.strip()):,} characters; the limit is "
            f"{limit:,}. Write a shorter one."
        )
    raise ValidationError(message)


def check_text(text: str | None, what: str) -> str | None:
    """Refuse a description edit that a deploy would refuse in a header or a translation file.

    Parameters
    ----------
    text
        The new description, or `None` to reset the edit.
    what
        What is described, for the message (``"table silver.orders"``).

    Returns
    -------
    str or None
        `text` without surrounding whitespace, as it is stored.

    Raises
    ------
    ValidationError
        If `text` is blank, longer than `MAX_DESCRIPTION_LENGTH` characters, or has a character
        a deploy refuses; the message names the next step.
    """
    return _checked(text, what, "description", MAX_DESCRIPTION_LENGTH)


def check_label(text: str | None, what: str) -> str | None:
    """Refuse a label edit that a deploy would refuse: `checked_label`'s rules.

    Parameters
    ----------
    text
        The new label, or `None` to reset.
    what
        What is labelled, for the message (``"table silver.orders"``).

    Returns
    -------
    str or None
        `text` without surrounding whitespace, as it is stored.

    Raises
    ------
    ValidationError
        If `text` is blank, of more than one line, longer than `MAX_LABEL_CHARS` characters, or
        has a character a deploy refuses; the message names the next step.
    """
    return _checked(text, what, "label", MAX_LABEL_CHARS)


def _text(value: object) -> str | None:
    """Read a description out of a stored manifest, which is untrusted.

    Parameters
    ----------
    value
        What the manifest holds.

    Returns
    -------
    str or None
        The text when it is a non-empty string, else `None`.
    """
    return value if isinstance(value, str) and value.strip() else None


def _apply_entry(
    session: Session, row: Table, entry: Mapping[str, Any], main_language: str | None
) -> None:
    """Write the project's texts and model of one manifest entry onto a table and its columns.

    Never touches an edit, and leaves an artifact alone. A column whose texts the header no longer
    has loses its project texts; a row left with no text at all is removed. The same holds for
    the entry's translations (`lakana_core.catalog.translations`).

    Parameters
    ----------
    session
        Database session.
    row
        The table.
    entry
        The manifest entry of the asset that produces it.
    main_language
        The manifest's `main_language`, or `None` when it declares none.
    """
    if row.table_type is TableType.ARTIFACT:
        return
    with session.no_autoflush:
        _write_entry(session, row, entry, main_language)


def _texts(declared: object) -> dict[str, str]:
    """Read a name → text map out of a stored manifest, which is untrusted.

    Parameters
    ----------
    declared
        What the manifest holds.

    Returns
    -------
    dict
        Name → text, for the string names whose text is a non-empty string.
    """
    return {
        name: text
        for name, raw in (declared.items() if isinstance(declared, Mapping) else ())
        if isinstance(name, str) and (text := _text(raw)) is not None
    }


def _write_entry(
    session: Session, row: Table, entry: Mapping[str, Any], main_language: str | None
) -> None:
    """Write the project's texts, model, health effects and drift of one manifest entry.

    `_apply_entry` without its guard.

    Parameters
    ----------
    session
        Database session, which must not flush while this reads (the table may be pending).
    row
        The table.
    entry
        The manifest entry.
    main_language
        The language of the header texts, or `None` for the instance's main language.
    """
    state = inspect(row)
    stored = not (state.pending or state.transient)
    if stored:
        lock_table(session, row)
    metadata = entry.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    row.description_project = _text(metadata.get("description"))
    row.label_project = _text(metadata.get("label"))
    row.text_language = main_language
    wanted = _texts(metadata.get("columns"))
    wanted_labels = _texts(metadata.get("column_labels"))
    existing = {
        r.column: r
        for r in session.scalars(
            select(ColumnDescription).where(ColumnDescription.table_id == row.id)
        )
    }
    for name in wanted.keys() | wanted_labels.keys():
        if name not in existing:
            session.add(
                ColumnDescription(
                    id=uuid.uuid4(),
                    table_id=row.id,
                    column=name,
                    description_project=wanted.get(name),
                    label_project=wanted_labels.get(name),
                )
            )
    for name, found in existing.items():
        found.description_project = wanted.get(name)
        found.label_project = wanted_labels.get(name)
        if all(
            text is None
            for text in (
                found.description_project,
                found.description_edited,
                found.label_project,
                found.label_edited,
            )
        ):
            session.delete(found)
    write_translations(session, row, entry_translations(entry), stored=stored)
    write_model_entry(session, row, entry)
    # Only a managed table has snapshots to watch; a damaged entry on any other kind is ignored.
    managed = row.table_type is TableType.ICEBERG
    row.health_effects = (entry_effects(entry).flat() or None) if managed else None
    # The `drift:` of a scoring asset watches its predictions per model version, after each run
    # (`lakana_core.drift.queue.mark_predictions_due`), never the table's commits.
    drift = entry_drift_config(entry) if managed and "predictions" not in entry else None
    before = stored_drift(row.drift_config)
    row.drift_config = None if drift is None else entry_drift(drift)
    if stored and (before is None or drift is None or before.reference != drift.reference):
        # A reference that no setting names any more is kept no longer than any profile.
        forget_references(session, row.id)


def _entries(manifest: object) -> dict[str, Mapping[str, Any]]:
    """Index a stored manifest's assets by table name, skipping what is malformed.

    Parameters
    ----------
    manifest
        A manifest.

    Returns
    -------
    dict
        Dotted table name → asset entry.
    """
    assets = manifest.get("assets") if isinstance(manifest, Mapping) else None
    return {
        entry["table"]: entry
        for entry in (assets if isinstance(assets, list) else [])
        if isinstance(entry, Mapping) and isinstance(entry.get("table"), str)
    }


def _masked_entries(
    session: Session, manifest: object, scan: ScanRecord | None
) -> dict[str, Mapping[str, Any]]:
    """Index a manifest's assets with each stored credential span of their texts hidden.

    The texts a deploy writes onto the catalog (descriptions, labels, column texts, their
    translations) come from the asset's `metadata`; each string there is shown with the spans the
    deploy or the sweep stored for it (`credential_texts`), so the catalog never holds the value.
    A string without a stored row has not been scanned (a rollback to a version the sweep has not
    reached) and is written as nothing; the sweep writes it again once it has scanned the
    version.

    Parameters
    ----------
    session
        Database session.
    manifest
        The manifest.
    scan
        The version's scan record: its patterns of ``secrets_scan: allow:`` and the values its
        comments excuse; `None` when it has none.

    Returns
    -------
    dict
        As `_entries`, each `metadata` a hidden copy.
    """
    entries = _entries(manifest)
    hider = TextHider.of(
        stored_spans(
            session,
            [
                text_key(text)
                for entry in entries.values()
                for text, _ in manifest_strings({"assets": [{"metadata": entry.get("metadata")}]})
            ],
        ),
        scan,
    )
    masked: dict[str, Mapping[str, Any]] = {}
    for dotted, entry in entries.items():
        path = entry.get("path")
        masked[dotted] = {
            **entry,
            "metadata": hider.value(entry.get("metadata"), path if isinstance(path, str) else None),
        }
    return masked


def sync_project_descriptions(
    session: Session, environment_id: uuid.UUID, manifest: object, scan: ScanRecord | None = None
) -> None:
    """Write a project's descriptions, models and health effects onto an environment's tables.

    Called by a deploy and a rollback, in their transaction, with the manifest that becomes
    current. A table the project produces but no run has created yet is skipped; it gets its
    text when it is created (`sync_created_table`). Nothing is committed here.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.
    manifest
        The manifest of the project version that becomes current.
    scan
        Its scan record; a text's stored credential spans are hidden unless a pattern of
        ``secrets_scan: allow:`` names the asset's file or the version's comment excuses the
        value (`_masked_entries`).
    """
    main_language = manifest_main_language(manifest)
    for dotted, entry in _masked_entries(session, manifest, scan).items():
        row = find_project_table(session, environment_id, dotted)
        if row is not None:
            _apply_entry(session, row, entry, main_language)


def sync_created_table(
    session: Session, environment_id: uuid.UUID, row: Table, dotted: str
) -> None:
    """Give a table that was just created the project text, model and effects of its deployment.

    Nothing is committed here; the caller's commit carries it.

    Parameters
    ----------
    session
        Database session.
    environment_id
        The environment.
    row
        The new table, already added to the session.
    dotted
        Its dotted name.
    """
    with session.no_autoflush:
        manifests = list(
            session.execute(
                select(JobVersion.manifest_json, JobVersion.credential_scan_json)
                .join(
                    EnvironmentDeployment,
                    EnvironmentDeployment.current_job_version_id == JobVersion.id,
                )
                .where(EnvironmentDeployment.environment_id == environment_id)
            )
        )
    for manifest, scan in manifests:
        if dotted not in _entries(manifest):
            continue
        entry = _masked_entries(session, manifest, ScanRecord.from_json(scan))[dotted]
        _apply_entry(session, row, entry, manifest_main_language(manifest))
        return


def edit_table(row: Table, text: str | None) -> tuple[int, int]:
    """Set or reset the edit of a table's description.

    Parameters
    ----------
    row
        The table.
    text
        The new text, or `None` to reset.

    Returns
    -------
    tuple of (int, int)
        The length of the edit before and after (`0` for none).
    """
    old = len(row.description_edited or "")
    row.description_edited = text
    return old, len(text or "")


def edit_table_label(row: Table, text: str | None) -> tuple[int, int]:
    """Set or reset the edit of a table's main-language label.

    Parameters
    ----------
    row
        The table.
    text
        The new label, or `None` to reset.

    Returns
    -------
    tuple of (int, int)
        The length of the edit before and after (`0` for none).
    """
    old = len(row.label_edited or "")
    row.label_edited = text
    return old, len(text or "")


def edit_column(
    session: Session,
    table_id: uuid.UUID,
    column: str,
    text: str | None,
    by: uuid.UUID,
    *,
    field: Literal["description", "label"] = "description",
) -> tuple[int, int]:
    """Set or reset the edit of a column's main-language description or label.

    The column's row is removed once none of its four texts (project and edited description and
    label) is left.

    Parameters
    ----------
    session
        Database session.
    table_id
        The table.
    column
        The column's name.
    text
        The new text, or `None` to reset.
    by
        The principal who edits.
    field
        Which text: ``"description"`` (the default) or ``"label"``.

    Returns
    -------
    tuple of (int, int)
        The length of the edit before and after (`0` for none).
    """
    attribute = "description_edited" if field == "description" else "label_edited"
    found = session.execute(
        select(ColumnDescription)
        .where(ColumnDescription.table_id == table_id, ColumnDescription.column == column)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    old = len((getattr(found, attribute) if found is not None else None) or "")
    if found is None:
        if text is None:
            return 0, 0
        found = ColumnDescription(id=uuid.uuid4(), table_id=table_id, column=column)
        session.add(found)
    setattr(found, attribute, text)
    found.updated_by = by
    found.updated_at = datetime.now(UTC)
    if all(
        value is None
        for value in (
            found.description_project,
            found.description_edited,
            found.label_project,
            found.label_edited,
        )
    ):
        session.delete(found)
    return old, len(text or "")
