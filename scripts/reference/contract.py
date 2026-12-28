"""The contract snapshots: SDK, CLI, settings, project files and MCP tools as JSON.

Each surface the stability promise covers besides the REST API gets one file in
``docs/contract/``, ``{"surface": ..., "items": {key: {...}}}`` with the items sorted and one
item per line, so that a pull request's diff of the file reads as a list of what changed.
``scripts/contract_diff.py`` compares a pull request's snapshot with the base branch's in the
``conventional`` check and calls each difference breaking, additive or, for a changed SDK
type, in need of review.

A snapshot holds what a caller relies on and no text: names, parameters and their kind, order,
whether they are required, their defaults and (in the SDK) their annotations and what a call
returns; options and every spelling; types, defaults, bounds and allowed values; the fields of a
tool's answer and whether it only reads; deprecation markers. Help texts and docstrings are left
out, so rewording one never touches a snapshot.
"""

from __future__ import annotations

import ast
import dataclasses
import enum
import inspect
import json
import textwrap
import types
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, Union, get_args, get_origin

import typer
from typer._click import Command, Parameter
from typer.core import TyperArgument, TyperGroup, TyperOption

from lakana._deprecation import DEPRECATED_ATTR
from scripts.reference.sdk import (
    DOCUMENTED_MODULES,
    TYPES_MODULE,
    SdkApi,
    annotation_text,
    class_namespace,
    field_type,
    fields_of,
    import_path,
    members,
    sdk_api,
    sdk_default,
)
from scripts.reference.settings import bounds_of, merged_variables, type_text

if TYPE_CHECKING:
    from pydantic_settings import BaseSettings

    from lakana.mcp._tools import Tool
    from lakana_core.deprecation import DeprecatedKey, RenamedSetting

CONTRACT_DIR = "docs/contract"
"""The repository directory of the snapshots."""
SURFACES = ("sdk", "cli", "settings", "project-files", "mcp")
"""The surfaces with a snapshot, each in ``CONTRACT_DIR/<surface>.json``."""

Item = dict[str, Any]

_PARAMETER_KINDS = {
    inspect.Parameter.POSITIONAL_ONLY: "positional only",
    inspect.Parameter.POSITIONAL_OR_KEYWORD: "positional or keyword",
    inspect.Parameter.KEYWORD_ONLY: "keyword only",
    inspect.Parameter.VAR_POSITIONAL: "*args",
    inspect.Parameter.VAR_KEYWORD: "**kwargs",
}
_SCHEMA_BOUNDS = (
    "minimum",
    "exclusiveMinimum",
    "maximum",
    "exclusiveMaximum",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
)


def snapshot_path(surface: str) -> str:
    """Name the file of a surface's snapshot.

    Parameters
    ----------
    surface
        One of `SURFACES`.

    Returns
    -------
    str
        Its repository path, for example ``docs/contract/sdk.json``.
    """
    return f"{CONTRACT_DIR}/{surface}.json"


def render_snapshot(surface: str, items: Mapping[str, Item]) -> str:
    """Write a snapshot as JSON with one item per line.

    Parameters
    ----------
    surface
        The surface's name.
    items
        Each item's value by its key.

    Returns
    -------
    str
        ``{"surface": ..., "items": {...}}``, the items sorted by key, each value's keys sorted.
    """
    lines = [
        f"    {json.dumps(key, ensure_ascii=False)}: "
        f"{json.dumps(items[key], ensure_ascii=False, sort_keys=True)}"
        for key in sorted(items)
    ]
    body = ",\n".join(lines)
    return (
        "{\n"
        f'  "surface": {json.dumps(surface)},\n'
        '  "items": {' + (f"\n{body}\n  " if lines else "") + "}\n"
        "}\n"
    )


def _deprecated(item: Item, holder: object) -> Item:
    """Copy a deprecation marker into an item.

    Parameters
    ----------
    item
        The item, changed in place.
    holder
        The function, class or callback that may carry `DEPRECATED_ATTR`.

    Returns
    -------
    dict
        `item`, with ``deprecated`` when `holder` is deprecated.
    """
    marker = getattr(holder, DEPRECATED_ATTR, None)
    if marker is not None:
        item["deprecated"] = dict(marker)
    return item


# The SDK.


def _parameters(func: Callable[..., Any], *, bound: bool) -> list[Item]:
    """Describe the parameters a caller passes to a function.

    Parameters
    ----------
    func
        The function; a deprecated alias is read through to the function it calls.
    bound
        Whether the first parameter (``self`` or ``cls``) is bound, and so left out.

    Returns
    -------
    list of dict
        In order, each parameter's ``name``, ``kind`` and ``required``, its ``default``
        (written as the reference writes it) when it has one, and its ``annotation`` as the
        reference writes it, when it has one.
    """
    func = inspect.unwrap(func)
    namespace = getattr(func, "__globals__", {})
    params = list(inspect.signature(func).parameters.values())
    found: list[Item] = []
    for param in params[1:] if bound else params:
        variadic = param.kind in {param.VAR_POSITIONAL, param.VAR_KEYWORD}
        entry: Item = {
            "name": param.name,
            "kind": _PARAMETER_KINDS[param.kind],
            "required": param.default is param.empty and not variadic,
        }
        if param.default is not param.empty:
            entry["default"] = sdk_default(param.default)
        shown = annotation_text(param.annotation, namespace, default=param.default)
        if shown:
            entry["annotation"] = shown
        found.append(entry)
    return found


def _returns(item: Item, func: Callable[..., Any]) -> Item:
    """Copy what a function or a property gives into its item.

    Parameters
    ----------
    item
        The item, changed in place.
    func
        The function, or a property's getter; a deprecated alias is read through.

    Returns
    -------
    dict
        `item`, with ``returns``, the return annotation as the reference writes it, when the
        function has one.
    """
    func = inspect.unwrap(func)
    returns = inspect.signature(func).return_annotation
    shown = annotation_text(returns, getattr(func, "__globals__", {}))
    if shown:
        item["returns"] = shown
    return item


def _member_items(prefix: str, cls: type) -> dict[str, Item]:
    """Describe the public methods and properties of a class.

    Parameters
    ----------
    prefix
        What a caller writes before a member's name, for example ``lakana.Client.tables``.
    cls
        The class.

    Returns
    -------
    dict of str to dict
        One item per member: its ``kind``, what it ``returns`` and, for one that is called, its
        ``parameters``.
    """
    items: dict[str, Item] = {}
    for name, kind, func in members(cls):
        item: Item = {"kind": kind}
        if kind != "property":
            item["parameters"] = _parameters(func, bound=kind != "static")
        items[f"{prefix}.{name}"] = _deprecated(_returns(item, func), func)
    return items


def _attribute_names(target: ast.expr) -> list[str]:
    """Name the public attributes of ``self`` an assignment target sets.

    Parameters
    ----------
    target
        One target: ``self.a``, or a tuple or list of targets (``self.a, self.b``), with
        ``*self.rest`` among them.

    Returns
    -------
    list of str
        The public names; an attribute of another object (``self.model.x``) or an item
        (``self.params["a"]``) names none.
    """
    if isinstance(target, ast.Tuple | ast.List):
        return [name for element in target.elts for name in _attribute_names(element)]
    if isinstance(target, ast.Starred):
        return _attribute_names(target.value)
    if (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == "self"
        and not target.attr.startswith("_")
    ):
        return [target.attr]
    return []


def _init_attributes(cls: type) -> list[str]:
    """Find the public attributes a class's own constructor sets.

    Parameters
    ----------
    cls
        A class that defines ``__init__``.

    Returns
    -------
    list of str
        Each ``self.<name> = ...`` (annotated or not, or among the targets of a tuple
        assignment such as ``self.a, self.b = ...``) of a public name, sorted.
    """
    init = ast.parse(textwrap.dedent(inspect.getsource(cls.__init__))).body[0]
    names: set[str] = set()
    for node in ast.walk(init):
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        for target in targets:
            names.update(_attribute_names(target))
    return sorted(names)


def _class_items(key: str, cls: type) -> dict[str, Item]:
    """Describe a class the reference documents, with its members.

    Parameters
    ----------
    key
        Its key: the import path, or ``data class X``.
    cls
        The class.

    Returns
    -------
    dict of str to dict
        The class (`_data_class_item`; a class that is no data class and has a constructor of
        its own, such as ``lakana.Model``, as ``class`` with the constructor's ``parameters``),
        each attribute its constructor sets, and its methods and properties.
    """
    if dataclasses.is_dataclass(cls) or issubclass(cls, enum.Enum) or "__init__" not in vars(cls):
        items = {key: _data_class_item(cls)}
    else:
        items = {key: {"kind": "class", "parameters": _parameters(cls.__init__, bound=True)}}
        items |= {f"{key}.{name}": {"kind": "attribute"} for name in _init_attributes(cls)}
    return items | _member_items(key, cls)


def _data_class_item(cls: type) -> Item:
    """Describe a data class or an enumeration.

    Parameters
    ----------
    cls
        The class.

    Returns
    -------
    dict
        An enumeration's ``values``; a data class's ``fields``, by keyword (their order is not
        promised), each with ``required`` and its ``default``.
    """
    if issubclass(cls, enum.Enum):
        return {"kind": "enum", "values": [member.value for member in cls]}
    fields: list[Item] = []
    namespace = class_namespace(cls)
    for field in sorted(fields_of(cls), key=lambda f: f.name):
        entry: Item = {"name": field.name}
        if field.default is not dataclasses.MISSING:
            entry |= {"required": False, "default": sdk_default(field.default)}
        elif field.default_factory is not dataclasses.MISSING:
            entry |= {"required": False, "default": "(made per object)"}
        else:
            entry["required"] = True
        entry["annotation"] = annotation_text(
            field_type(cls, field), namespace, default=field.default
        )
        fields.append(entry)
    return {"kind": "data class", "fields": fields}


def _error_item(cls: type, base: str) -> Item:
    """Describe an error.

    Parameters
    ----------
    cls
        The error.
    base
        The name of its nearest documented base class.

    Returns
    -------
    dict
        Its base and, when it has a constructor of its own, the parameters.
    """
    item: Item = {"kind": "error", "base": base}
    if "__init__" in vars(cls):
        item["parameters"] = _parameters(cls.__init__, bound=True)
    return item


def sdk_items(api: SdkApi, package: str, client_cls: type) -> dict[str, Item]:
    """Describe what the SDK reference documents (D1), the SDK's promise.

    Parameters
    ----------
    api
        What the reference documents (`scripts.reference.sdk.sdk_api`).
    package
        The package's name, for example ``lakana``.
    client_cls
        The client class.

    Returns
    -------
    dict of str to dict
        Every exported name as ``lakana.X``; every function and class of a documented module by
        its full name (``lakana.ingest.files.read``), and one the package exports as an
        ``alias`` of the export (``lakana.ml.log_metrics``); the client's attributes, members
        and resources as ``lakana.Client.x``, a resource's methods as
        ``lakana.Client.tables.get``; every data class by its import path, or as
        ``data class X`` when it has none, with its members.
    """
    items: dict[str, Item] = {}
    client = next(f"{package}.{name}" for name, obj in api.exported if obj is client_cls)
    for name, obj in api.exported:
        key = f"{package}.{name}"
        if obj is client_cls:
            items[key] = {"kind": "class", "parameters": _parameters(obj.__init__, bound=True)}
        elif isinstance(obj, type) and issubclass(obj, BaseException):
            items[key] = _error_item(obj, api.base_name(obj, package))
        elif inspect.isfunction(obj):
            items[key] = _deprecated(
                _returns({"kind": "function", "parameters": _parameters(obj, bound=False)}, obj),
                obj,
            )
        elif not isinstance(obj, type):
            items[key] = {"kind": "value"}
    for path, func in api.module_functions:
        items[path] = _deprecated(
            _returns({"kind": "function", "parameters": _parameters(func, bound=False)}, func),
            func,
        )
    for path, cls in api.module_classes:
        items |= _class_items(path, cls)
    for path, cls in api.module_errors:
        items[path] = _error_item(cls, api.base_name(cls, package))
    for path, value, _ in api.module_values:
        items[path] = {"kind": "value", "value": value}
    for path, name in api.module_aliases:
        items[path] = {"kind": "alias", "of": name}
    for attribute in api.attributes:
        items[f"{client}.{attribute.name}"] = {"kind": "attribute"}
    items |= _member_items(client, client_cls)
    for resources in api.modules.values():
        for resource in resources:
            prefix = f"{client}.{resource.attribute}"
            items[prefix] = {"kind": "resource"}
            items |= _member_items(prefix, resource.cls)
    exported = api.public
    for cls in api.classes:
        key = import_path(cls, exported, package, api.types) or f"data class {cls.__name__}"
        items |= _class_items(key, cls)
    return items


# The CLI.


def _json_value(value: object) -> object:
    """Turn a default into a JSON value.

    Parameters
    ----------
    value
        A click default.

    Returns
    -------
    object
        An enumeration member's value, a tuple as a list, a value JSON can hold as it is, and
        anything else as its text.
    """
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, (tuple, list)):
        return [_json_value(v) for v in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _cli_parameter(param: Parameter) -> Item:
    """Describe an argument or an option.

    Parameters
    ----------
    param
        A click parameter.

    Returns
    -------
    dict
        ``required``, ``default``, ``repeatable``, the allowed ``values`` of a choice; an
        argument's ``name`` and ``kind``; an option's ``spellings``, ``flag`` and ``hidden``,
        and a deprecated old spelling's marker.
    """
    desc = param.type_descriptor
    item: Item = {"required": bool(param.required), "default": _json_value(param.default)}
    if desc.is_list:
        item["repeatable"] = True
    if desc.is_choice:
        item["values"] = [_json_value(choice) for choice in desc.choices or ()]
    if isinstance(param, TyperArgument):
        return {"name": param.name, "kind": "positional", **item}
    assert isinstance(param, TyperOption)
    item["spellings"] = [*param.opts, *param.secondary_opts]
    if param.is_flag:
        item["flag"] = True
    if param.hidden:
        item["hidden"] = True
    return _deprecated(item, param.callback)


def _command_items(
    command: Command, path: str, parent: Mapping[str, str] | None = None
) -> dict[str, Item]:
    """Describe a command and every command below it, hidden ones included.

    Parameters
    ----------
    command
        A click command or group.
    path
        The words that reach it, for example ``lakana runs list``.
    parent
        The deprecation marker of the group the command is in, when that is an old name.

    Returns
    -------
    dict of str to dict
        One item per command, by the words that reach it: its ``kind``, its ``arguments`` in
        order and its ``options``, whether help hides it, and a deprecated old name's marker.
    """
    group = isinstance(command, TyperGroup)
    item: Item = {
        "kind": "group" if group else "command",
        "arguments": [_cli_parameter(p) for p in command.params if isinstance(p, TyperArgument)],
        "options": [_cli_parameter(p) for p in command.params if isinstance(p, TyperOption)],
    }
    if command.hidden:
        item["hidden"] = True
    items = {path: _deprecated(item, command)}
    if parent is not None and "deprecated" not in item:
        instead = f"{parent['instead']} {path.rsplit(' ', 1)[-1]}"
        item["deprecated"] = {**parent, "instead": instead}
    if group:
        for name, child in command.commands.items():
            items |= _command_items(child, f"{path} {name}", item.get("deprecated"))
    return items


def cli_items(
    app: typer.Typer, exit_codes: Iterable[tuple[type, int]], prog: str = "lakana"
) -> dict[str, Item]:
    """Describe the command line: every command and its exit codes.

    Parameters
    ----------
    app
        The Typer app.
    exit_codes
        The errors and the exit code each ends the program with (``EXIT_CODES``).
    prog
        The program name the commands are typed with.

    Returns
    -------
    dict of str to dict
        Each command by the words that reach it (``lakana runs list``), and each exit code as
        ``exit code N`` with its ``meaning``: the errors that end with it, by name.
    """
    items = _command_items(typer.main.get_command(app), prog)
    meanings: dict[int, list[str]] = {}
    for error, code in exit_codes:
        meanings.setdefault(code, []).append(error.__name__)
    for code, names in meanings.items():
        items[f"exit code {code}"] = {"kind": "exit code", "meaning": sorted(names)}
    return items


# The settings.


def _literal_values(annotation: object) -> list[Any] | None:
    """Find the values a ``Literal`` annotation allows, through ``| None``.

    Parameters
    ----------
    annotation
        A field annotation.

    Returns
    -------
    list or None
        The allowed values, or ``None`` when the annotation is no ``Literal``.
    """
    origin = get_origin(annotation)
    if origin is Literal:
        return list(get_args(annotation))
    if origin is Union or origin is types.UnionType:
        for arg in get_args(annotation):
            values = _literal_values(arg)
            if values is not None:
                return values
    return None


def settings_items(
    sources: Sequence[tuple[str, type[BaseSettings]]], renamed: Sequence[RenamedSetting] = ()
) -> dict[str, Item]:
    """Describe every setting by its environment variable.

    Parameters
    ----------
    sources
        ``(reader, settings class)`` pairs, as for the settings reference.
    renamed
        The renamed settings, whose old names their new ones keep.

    Returns
    -------
    dict of str to dict
        Each ``LAKANA_*`` variable: its ``type`` and ``default`` as the settings reference
        writes them, ``required``, its numeric ``bounds``, the ``values`` of a closed list, the
        ``readers`` and the ``old_names`` still read.
    """
    items: dict[str, Item] = {}
    for name, entry in merged_variables(sources).items():
        field = entry["field"]
        item: Item = {
            "type": type_text(field.annotation),
            "default": entry["default"].strip("`"),
            "required": field.is_required(),
            "readers": sorted(entry["readers"]),
        }
        bounds = bounds_of(field)
        if bounds:
            item["bounds"] = bounds
        values = _literal_values(field.annotation)
        if values is not None:
            item |= {"type": "one of", "values": values}
        items[name] = item
    for setting in renamed:
        items[setting.new].setdefault("old_names", []).append(setting.old)
    return items


# The project files.


def _alternatives(
    schema: Mapping[str, Any], defs: Mapping[str, Any]
) -> list[tuple[str | None, Mapping[str, Any]]]:
    """Split a schema into its alternatives, each resolved.

    Parameters
    ----------
    schema
        A schema.
    defs
        The document's ``$defs``.

    Returns
    -------
    list of tuple
        Each alternative of an ``anyOf``, ``oneOf`` or ``allOf`` (the schema itself when it
        has none), with the definition its ``$ref`` names (or ``None``); a ``$ref`` is
        replaced by the definition, the schema's own settings (a ``default``) over it.
    """
    ref = schema.get("$ref")
    if ref is not None:
        name = ref.rpartition("/")[2]
        merged = {**defs[name], **{k: v for k, v in schema.items() if k != "$ref"}}
        return [(name, alt) for _, alt in _alternatives(merged, defs)]
    parts = schema.get("anyOf") or schema.get("oneOf") or schema.get("allOf")
    if not parts:
        return [(None, schema)]
    return [found for part in parts for found in _alternatives(part, defs)]


def _merge(items: dict[str, Item], key: str, item: Item) -> None:
    """Add an item, merging it with one already found at the same key.

    Parameters
    ----------
    items
        The items so far, changed in place.
    key
        The item's key.
    item
        The item; one of two alternatives that reach the same key is merged: both types,
        both lists of values (no list when one has none), required only when both are.
    """
    known = items.get(key)
    if known is None:
        items[key] = item
        return
    known["type"] = sorted({*known["type"], *item["type"]})
    known["required"] = known["required"] and item["required"]
    if "values" in known and "values" in item:
        known["values"] += [v for v in item["values"] if v not in known["values"]]
    else:
        known.pop("values", None)


def _place(schema: Mapping[str, Any], alternatives: Sequence[Mapping[str, Any]]) -> Item:
    """Describe one place of a project file from its alternatives.

    Parameters
    ----------
    schema
        The place's own schema, for its ``default``.
    alternatives
        Its alternatives, resolved.

    Returns
    -------
    dict
        Its JSON ``type``s; its ``default``; the allowed ``values`` when every alternative but
        ``null`` lists them; its ``bounds`` and ``pattern``.
    """
    types_: set[str] = set()
    values: list[Any] | None = []
    bounds: dict[str, Any] = {}
    item: Item = {}
    for alt in alternatives:
        kind = alt.get("type", "any")
        types_.update([kind] if isinstance(kind, str) else kind)
        given = alt["enum"] if "enum" in alt else [alt["const"]] if "const" in alt else None
        if kind == "null":
            continue
        if values is not None and given is not None:
            values += [v for v in given if v not in values]
        else:
            values = None
        bounds |= {name: alt[name] for name in _SCHEMA_BOUNDS if name in alt}
        if "pattern" in alt:
            item["pattern"] = alt["pattern"]
    item["type"] = sorted(types_)
    if "default" in schema:
        item["default"] = schema["default"]
    if values:
        item["values"] = values
    if bounds:
        item["bounds"] = bounds
    return item


def _schema_items(
    schema: Mapping[str, Any],
    defs: Mapping[str, Any],
    key: str,
    items: dict[str, Item],
    *,
    required: bool,
    seen: frozenset[str] = frozenset(),
) -> None:
    """Describe one place of a project file and every place below it.

    Parameters
    ----------
    schema
        The place's schema.
    defs
        The document's ``$defs``.
    key
        The place's key: the file, ``:``, then the keys, ``*`` for any key of a mapping and
        ``[]`` for any item of a list, for example ``lakana.yaml:jobs.*.schedule``.
    items
        The items so far, changed in place.
    required
        Whether the place must be given when the place above it is.
    seen
        The definitions on the way here, so that a recursive one ends.
    """
    alternatives = _alternatives(schema, defs)
    if not key.endswith(":"):
        _merge(items, key, {**_place(schema, [a for _, a in alternatives]), "required": required})
    sep = "" if key.endswith(":") else "."
    for ref, alt in alternatives:
        if ref in seen:
            continue
        below = seen | {ref} if ref else seen
        needed = set(alt.get("required", ()))
        for name, child in alt.get("properties", {}).items():
            _schema_items(
                child, defs, f"{key}{sep}{name}", items, required=name in needed, seen=below
            )
        extra = alt.get("additionalProperties")
        if isinstance(extra, Mapping):
            _schema_items(extra, defs, f"{key}{sep}*", items, required=False, seen=below)
        if isinstance(alt.get("items"), Mapping):
            _schema_items(alt["items"], defs, f"{key}[]", items, required=False, seen=below)


def schema_items(file: str, schema: Mapping[str, Any], *, at: str = "") -> dict[str, Item]:
    """Describe a project file from the JSON schema of the model that reads it.

    Parameters
    ----------
    file
        The kind of file, for example ``lakana.yaml`` or ``front matter``.
    schema
        The model's JSON schema (``Model.model_json_schema()``).
    at
        Where in the file the model is read: empty for the whole file, ``*`` for each key of
        the file, ``glossary.*`` for each key under ``glossary``.

    Returns
    -------
    dict of str to dict
        Each place by its key (``lakana.yaml:jobs.*.schedule``): its JSON ``type``s, whether it
        is ``required``, its ``default``, the allowed ``values``, ``bounds`` and ``pattern``.
    """
    items: dict[str, Item] = {}
    _schema_items(schema, schema.get("$defs", {}), f"{file}:{at}", items, required=False)
    return items


def access_file_items() -> dict[str, Item]:
    """Describe the access file, which is read without a model, from the reader's own lists.

    Returns
    -------
    dict of str to dict
        Each key of the access file (``access file:grants[].role``), with the ``values`` the
        reader allows where it allows a fixed list.
    """
    from lakana_core.access import file as access
    from lakana_core.auth import Action
    from lakana_core.grants.roles import Role

    root = "access file:"
    items: dict[str, Item] = {f"{root}{key}": {} for key in access.TOP_KEYS}
    items[f"{root}version"] = {"values": [1]}
    items[f"{root}manages[]"] = {}
    items[f"{root}groups.*"] = {}
    items[f"{root}groups.*.members"] = {}
    items[f"{root}groups.*.members[]"] = {}
    items[f"{root}service_accounts[]"] = {}
    for key in access.GRANT_KEYS:
        items[f"{root}grants[].{key}"] = {}
    items[f"{root}grants[].role"] = {"values": [role.value for role in Role]}
    items[f"{root}grants[].action"] = {"values": [action.value for action in Action]}
    for key in (*access.ROW_FILTER_KEYS, *access.COLUMN_MASK_KEYS):
        items[f"{root}policies[].{key}"] = {}
    items[f"{root}policies[].kind"] = {"values": list(access.POLICY_KINDS)}
    for key in access.CI_KEYS:
        items[f"{root}ci_trust[].{key}"] = {}
    items[f"{root}ci_trust[].kinds[]"] = {"values": list(access.CI_KINDS)}
    for key in (f"{root}grants[].to", f"{root}policies[].to"):
        items[key] = {"values": [f"{prefix}NAME" for prefix in access.SUBJECT_PREFIXES]}
    return items


def mark_deprecated_keys(items: dict[str, Item], keys: Iterable[DeprecatedKey]) -> None:
    """Mark the deprecated keys of the project files, as the SDK and the CLI mark theirs.

    Parameters
    ----------
    items
        The project files' items, changed in place.
    keys
        The deprecated keys (``DEPRECATED_KEYS``).

    Raises
    ------
    ValueError
        When a deprecated key names no key the models read.
    """
    for entry in keys:
        key = f"{entry.file}:{'.'.join(entry.path)}"
        if key not in items:
            raise ValueError(
                f"DEPRECATED_KEYS deprecates {key}, which no model of the project files reads; "
                "the model keeps accepting a deprecated key, so spell its path as "
                "docs/contract/project-files.json does."
            )
        items[key]["deprecated"] = {
            "since": entry.since.isoformat(),
            "removed_in": entry.removed_in,
            "instead": entry.instead,
        }


def project_file_items() -> dict[str, Item]:
    """Describe every project file a deploy or ``lakana access apply`` reads.

    Returns
    -------
    dict of str to dict
        The items of `lakana.yaml`, the header of an SQL asset (``front matter``, also the
        arguments of a Python asset's decorator), the header of a check (``check header``), a
        file under ``translations/`` and one under ``glossary/``, and the access file; a
        deprecated key (``DEPRECATED_KEYS``) carries its marker.
    """
    from lakana_core.deprecation import DEPRECATED_KEYS
    from lakana_core.projects.checks import CheckMetadata
    from lakana_core.projects.frontmatter import AssetMetadata
    from lakana_core.projects.glossary import TermSpec, TermTexts
    from lakana_core.projects.project_config import ProjectConfig
    from lakana_core.projects.translations import TableTranslation

    items = {
        **schema_items("lakana.yaml", ProjectConfig.model_json_schema()),
        **schema_items("front matter", AssetMetadata.model_json_schema()),
        **schema_items("check header", CheckMetadata.model_json_schema()),
        **schema_items("translation", TableTranslation.model_json_schema(), at="*"),
        **schema_items("translation", TermTexts.model_json_schema(), at="glossary.*"),
        **schema_items("glossary", TermSpec.model_json_schema(), at="*"),
        **access_file_items(),
    }
    mark_deprecated_keys(items, DEPRECATED_KEYS)
    return items


# The tools for AI agents.


def places(schema: Mapping[str, Any]) -> dict[str, Item]:
    """Describe every place of a tool's input or answer.

    Parameters
    ----------
    schema
        Its JSON schema.

    Returns
    -------
    dict of str to dict
        Each place by its path (``items[].name``), in the schema's order, as `schema_items`
        describes it.
    """
    return {key.removeprefix(":"): item for key, item in schema_items("", schema).items()}


def tool_items(tools: Iterable[Tool]) -> dict[str, Item]:
    """Describe the tools of the MCP server.

    Parameters
    ----------
    tools
        The registry (``lakana.mcp._tools.TOOLS``).

    Returns
    -------
    dict of str to dict
        Each tool by its name: whether it is ``read_only`` and offered ``with_metadata_only``, the
        values of ``--allow`` that offer it (``with_allow``, empty when it needs none), the
        fields of its answer that ``--metadata-only`` leaves empty (``null_with_metadata_only``),
        its ``parameters`` as a caller passes them, and the ``answer``: the JSON types of each
        field by its path (``items[].name``).
    """
    return {
        tool.name: {
            "kind": "tool",
            "read_only": tool.read_only,
            "with_metadata_only": not tool.data,
            "with_allow": sorted(tool.allow),
            "null_with_metadata_only": sorted(tool.quoting),
            "parameters": [
                {"name": name, "kind": "keyword only", **item}
                for name, item in places(tool.input_schema()).items()
            ],
            "answer": {name: item["type"] for name, item in places(tool.output_schema()).items()},
        }
        for tool in tools
    }


def real_snapshot(surface: str) -> str:
    """Generate one surface's snapshot from the real code.

    Parameters
    ----------
    surface
        One of `SURFACES`.

    Returns
    -------
    str
        The snapshot's text.
    """
    if surface == "sdk":
        import lakana
        from lakana.client import Client

        api = sdk_api(lakana, Client, "lakana.resources", DOCUMENTED_MODULES, TYPES_MODULE)
        return render_snapshot(surface, sdk_items(api, "lakana", Client))
    if surface == "cli":
        from lakana.cli._exit_codes import EXIT_CODES
        from lakana.cli.app import build_app

        return render_snapshot(surface, cli_items(build_app(), EXIT_CODES))
    if surface == "settings":
        from lakana_core.config import Settings as CoreSettings
        from lakana_core.deprecation import RENAMED_SETTINGS
        from lakana_server.settings import Settings as ServerSettings

        sources = [("server", ServerSettings), ("worker", CoreSettings)]
        return render_snapshot(surface, settings_items(sources, RENAMED_SETTINGS))
    if surface == "mcp":
        from lakana.mcp._tools import TOOLS

        return render_snapshot(surface, tool_items(TOOLS))
    return render_snapshot(surface, project_file_items())


def real_snapshots() -> dict[str, str]:
    """Generate every snapshot from the real code.

    Returns
    -------
    dict of str to str
        Each snapshot's text by its repository path.
    """
    return {snapshot_path(surface): real_snapshot(surface) for surface in SURFACES}
