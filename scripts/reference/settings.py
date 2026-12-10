"""The settings reference: every ``LAKANA_*`` variable of the settings models."""

from __future__ import annotations

import types
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, SecretStr
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings

from scripts.reference.text import NOT_DOCUMENTED, REGENERATE, cell, docstring_parameters

if TYPE_CHECKING:
    from lakana_core.deprecation import RenamedSetting

SETTINGS_PAGE = "reference/settings.md"


def _is_model(annotation: object) -> bool:
    """Tell whether an annotation is a nested settings model.

    Parameters
    ----------
    annotation
        A field annotation.

    Returns
    -------
    bool
        True for a ``BaseModel`` subclass.
    """
    return isinstance(annotation, type) and issubclass(annotation, BaseModel)


def type_text(annotation: object) -> str:
    """Name a field's type for a reader.

    Parameters
    ----------
    annotation
        A field annotation.

    Returns
    -------
    str
        For example ``whole number``, ``true or false`` or ```a`, `b```.
    """
    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        parts = [a for a in get_args(annotation) if a is not type(None)]
        return " or ".join(dict.fromkeys(type_text(p) for p in parts))
    if origin is Literal:
        return ", ".join(f"`{a}`" for a in get_args(annotation))
    if origin is list:
        return "list"
    if origin is dict:
        return "mapping"
    simple = {
        int: "whole number",
        float: "number",
        bool: "true or false",
        str: "text",
        Path: "path",
        SecretStr: "secret text",
    }
    return simple.get(annotation, getattr(annotation, "__name__", str(annotation)))


_BOUND_WORDS = (("gt", "above {}"), ("ge", "{} or more"), ("lt", "below {}"), ("le", "{} or less"))


def bounds_of(field: FieldInfo) -> dict[str, float]:
    """Read a field's numeric bounds.

    Parameters
    ----------
    field
        A pydantic field.

    Returns
    -------
    dict of str to float
        ``gt``, ``ge``, ``lt`` and ``le``, each the field has, in that order.
    """
    found: dict[str, float] = {}
    for item in field.metadata:
        for attr, _ in _BOUND_WORDS:
            value = getattr(item, attr, None)
            if value is not None:
                found[attr] = value
    return found


def _bounds(field: FieldInfo) -> str:
    """Describe a field's numeric bounds.

    Parameters
    ----------
    field
        A pydantic field.

    Returns
    -------
    str
        For example ``above 0`` or ``1 or more``; empty when it has none.
    """
    bounds = bounds_of(field)
    return ", ".join(
        template.format(f"{bounds[attr]:g}" if isinstance(bounds[attr], float) else bounds[attr])
        for attr, template in _BOUND_WORDS
        if attr in bounds
    )


def _default_text(field: FieldInfo, value: object) -> str:
    """Describe a field's default for a reader.

    Parameters
    ----------
    field
        A pydantic field.
    value
        The default of the field on the instance that owns it.

    Returns
    -------
    str
        ``required``, ``not set`` or the value in code formatting.
    """
    if field.is_required():
        return "required"
    if value is None:
        return "not set"
    if isinstance(value, bool):
        return "`true`" if value else "`false`"
    if isinstance(value, SecretStr):
        return "not set"
    if isinstance(value, list) and not value:
        return "empty"
    if isinstance(value, float) and value == int(value):
        value = int(value)
    return f"`{value}`"


def _variables(
    model: type[BaseModel], prefix: str, owner: BaseModel | None, group: str
) -> list[dict[str, Any]]:
    """List the environment variables a model reads.

    Parameters
    ----------
    model
        A settings model or a nested model.
    prefix
        The text every variable name starts with.
    owner
        The default instance of the model, for default values; ``None`` when it has none.
    group
        The top-level field these variables belong to (empty for the model's own fields).

    Returns
    -------
    list of dict
        One entry per variable with its name, group, type, default and description, and its
        pydantic field (``field``).
    """
    docs = docstring_parameters(model)
    found: list[dict[str, Any]] = []
    for name, field in model.model_fields.items():
        annotation = field.annotation
        value = getattr(owner, name, field.default) if owner is not None else field.default
        if _is_model(annotation):
            assert isinstance(annotation, type)
            found.extend(
                _variables(
                    annotation,
                    f"{prefix}{name.upper()}__",
                    value if isinstance(value, BaseModel) else None,
                    group or name,
                )
            )
            continue
        kind = type_text(annotation)
        bounds = _bounds(field)
        found.append(
            {
                "name": f"{prefix}{name.upper()}",
                "group": group,
                "type": f"{kind}, {bounds}" if bounds else kind,
                "default": _default_text(field, value),
                "text": docs.get(name, NOT_DOCUMENTED),
                "field": field,
            }
        )
    return found


def merged_variables(
    sources: Sequence[tuple[str, type[BaseSettings]]],
) -> dict[str, dict[str, Any]]:
    """List every variable of the settings models once, with the components that read it.

    Parameters
    ----------
    sources
        ``(reader, settings class)`` pairs: the component that reads the model, and the model.

    Returns
    -------
    dict of str to dict
        Each variable's entry (as `_variables` gives it, the first source's) by name, with
        ``readers``, the readers in the order of `sources`. A description missing from the first
        source is taken from a later one.
    """
    merged: dict[str, dict[str, Any]] = {}
    for reader, settings in sources:
        prefix = str(settings.model_config.get("env_prefix", ""))
        for entry in _variables(settings, prefix.upper(), None, ""):
            known = merged.setdefault(entry["name"], {**entry, "readers": []})
            if known["text"] == NOT_DOCUMENTED and entry["text"] != NOT_DOCUMENTED:
                known["text"] = entry["text"]
            known["readers"].append(reader)
    return merged


def render_settings(
    sources: Sequence[tuple[str, type[BaseSettings]]], renamed: Sequence[RenamedSetting] = ()
) -> str:
    """Render the settings reference page.

    Parameters
    ----------
    sources
        ``(reader, settings class)`` pairs: the component that reads the model, and the model.
        A variable more than one model has names every reader.
    renamed
        The renamed settings, whose old name each new one's description gives.

    Returns
    -------
    str
        The Markdown page.

    Raises
    ------
    ValueError
        When a renamed setting's new name is not a variable of the models.
    """
    merged = merged_variables(sources)
    for setting in renamed:
        if setting.new not in merged:
            raise ValueError(
                f"RENAMED_SETTINGS renames {setting.old} to {setting.new}, which no settings model "
                "reads. Spell the new name as the settings reference does."
            )
        merged[setting.new]["text"] += (
            f" Its old name `{setting.old}` is still read; it is deprecated since"
            f" {setting.since.isoformat()} and removed in {setting.removed_in}."
        )
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in merged.values():
        groups.setdefault(entry["group"], []).append(entry)
    out = [
        "# Settings reference",
        "",
        "<!-- Generated by scripts/generate_reference.py from the settings models. Do not edit by",
        f"hand: run `{REGENERATE}` and commit the result. -->",
        "",
        "Every `LAKANA_*` environment variable of the server and the workers. A nested setting",
        "joins its group and its name with two underscores: `LAKANA_RUN__LEASE_SECONDS` is the",
        '`lease_seconds` of the `run` group. "Read by" names the component that reads the',
        "variable; set a variable both read in the `x-lakana-env` block of the Compose file, which",
        "the server and every worker share. How to set them: [Deploy with",
        "Compose](../how-to/deploy-with-compose.md).",
        "",
        "An administrator sees the running server's values, with a secret only as set or not set,",
        "in **Settings → Configuration**, with `lakana configuration` or",
        "`GET /api/v1/settings/configuration`.",
        "",
        "Settings an administrator changes while the server runs are not environment variables:",
        "they live in the database. The session lengths, the token window and the lifetime of new",
        "API tokens (90 days by default, at most 1 to 365 days for people and for service",
        "accounts, and whether a token may never expire, off by default) are in",
        "**Settings → Sign-in**, `lakana sign-in settings` and `PATCH /api/v1/settings/sign-in`;",
        "see [Expiry of personal tokens](access.md#expiry-of-personal-tokens).",
        "",
    ]
    for group, entries in groups.items():
        title = f"`LAKANA_{group.upper()}__*`" if group else "General"
        out.extend([f"## {title}", "", "| Variable | Type | Default | Read by | Description |"])
        out.append("|---|---|---|---|---|")
        for entry in entries:
            out.append(
                f"| `{entry['name']}` | {cell(entry['type'])} | {cell(entry['default'])}"
                f" | {', '.join(entry['readers'])} | {cell(entry['text'])} |"
            )
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"
