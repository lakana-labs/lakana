"""The Python SDK reference, written from the docstrings of the ``lakana`` package."""

from __future__ import annotations

import ast
import dataclasses
import enum
import importlib
import inspect
import itertools
import re
import sys
import textwrap
import types
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar, get_args, get_origin

from lakana._deprecation import DEPRECATED_ATTR
from scripts.reference.text import (
    NOT_DOCUMENTED,
    NumpyDoc,
    cell,
    escape_text,
    paragraphs,
    parse_numpydoc,
    render_page,
    title_from_slug,
)

SDK_DIR = "reference/sdk"
"""The site directory of the Python SDK reference."""
DATA_CLASSES = "data-classes"
"""The page of the data classes, in `SDK_DIR`."""
DOCUMENTED_MODULES = (
    "lakana.ml",
    "lakana.ingest",
    "lakana.ingest.connections",
    "lakana.ingest.files",
    "lakana.ingest.rest",
    "lakana.ingest.sql",
)
"""The modules whose names the reference documents besides the exports, each by `__all__`."""
TYPES_MODULE = "lakana.types"
"""The module that exports every data class of the reference."""
_ANY_NUMBER = "any number"
_STATIC = "static"
_CLASS = "class"
_PROPERTY = "property"


@dataclass(frozen=True)
class SdkResource:
    """A resource object the client exposes.

    Parameters
    ----------
    attribute
        The client's attribute, for example ``tables``.
    cls
        The resource's class.
    note
        The attribute docstring written below the assignment, or empty.
    """

    attribute: str
    cls: type
    note: str


def client_resources(client_cls: type, package: str) -> list[SdkResource]:
    """Find the resources a client's (or a resource's) constructor sets.

    A resource is a public attribute the constructor sets to an instance of a class from the
    resources package. The class's name is looked up where the constructor was written.

    Parameters
    ----------
    client_cls
        The client class, or a resource class whose own resources are wanted.
    package
        The dotted name of the resources package, for example ``lakana.resources``.

    Returns
    -------
    list of SdkResource
        The resources in the order the constructor sets them.
    """
    namespace = client_cls.__init__.__globals__
    init = ast.parse(textwrap.dedent(inspect.getsource(client_cls.__init__))).body[0]
    assert isinstance(init, ast.FunctionDef)
    found: list[SdkResource] = []
    for index, node in enumerate(init.body):
        if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
            continue  # AnnAssign (ci_token) and the like
        target, call = node.targets[0], node.value
        if not (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == "self"
            and not target.attr.startswith("_")
            and isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
        ):
            continue
        cls = namespace.get(call.func.id)
        if not (isinstance(cls, type) and cls.__module__.startswith(package + ".")):
            continue
        after = init.body[index + 1] if index + 1 < len(init.body) else None
        note = (
            after.value.value
            if isinstance(after, ast.Expr)
            and isinstance(after.value, ast.Constant)
            and isinstance(after.value.value, str)
            else ""
        )
        found.append(SdkResource(target.attr, cls, inspect.cleandoc(note)))
    return found


@dataclass(frozen=True)
class ClientAttribute:
    """A public attribute the client's constructor declares with a type, that is no resource.

    Parameters
    ----------
    name
        The attribute, for example ``ci_token``.
    annotation
        Its annotation as the source spells it.
    note
        The attribute docstring written below the assignment, or empty.
    """

    name: str
    annotation: str
    note: str


def client_attributes(client_cls: type) -> list[ClientAttribute]:
    """Find the attributes a client's constructor declares with a type annotation.

    Parameters
    ----------
    client_cls
        The client class.

    Returns
    -------
    list of ClientAttribute
        Each ``self.<name>: <type> = ...`` of a public name, in the constructor's order.
    """
    init = ast.parse(textwrap.dedent(inspect.getsource(client_cls.__init__))).body[0]
    assert isinstance(init, ast.FunctionDef)
    found: list[ClientAttribute] = []
    for index, node in enumerate(init.body):
        if not isinstance(node, ast.AnnAssign):
            continue
        target = node.target
        if not (
            isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == "self"
            and not target.attr.startswith("_")
        ):
            continue
        after = init.body[index + 1] if index + 1 < len(init.body) else None
        note = (
            after.value.value
            if isinstance(after, ast.Expr)
            and isinstance(after.value, ast.Constant)
            and isinstance(after.value.value, str)
            else ""
        )
        found.append(
            ClientAttribute(target.attr, ast.unparse(node.annotation), inspect.cleandoc(note))
        )
    return found


def value_note(module: types.ModuleType, name: str) -> str:
    """Read the docstring written below a module's constant.

    Parameters
    ----------
    module
        A module.
    name
        A name it assigns at its top level.

    Returns
    -------
    str
        The docstring, or empty when it has none or the module no source.
    """
    try:
        body = ast.parse(inspect.getsource(module)).body
    except (OSError, TypeError):  # a module without a source file
        return ""
    for node, after in itertools.pairwise(body):
        targets = getattr(node, "targets", None) or [getattr(node, "target", None)]
        if any(isinstance(target, ast.Name) and target.id == name for target in targets):
            text = after.value if isinstance(after, ast.Expr) else None
            if isinstance(text, ast.Constant) and isinstance(text.value, str):
                return inspect.cleandoc(text.value)
    return ""


class _Shown:
    """Text that ``inspect`` writes as it is, in a signature.

    Parameters
    ----------
    text
        The text.
    """

    def __init__(self, text: str) -> None:
        self.text = text

    def __repr__(self) -> str:
        return self.text


_PRIVATE_NAME = re.compile(r"(?<![\w.])_[A-Za-z]\w*")
"""A private name in an annotation: ``_Unset``, not ``lakana._x`` or ``__version__``."""


def annotation_text(
    annotation: object,
    namespace: Mapping[str, Any],
    *,
    default: object = inspect.Parameter.empty,
    where: str = "",
) -> str:
    """Write an annotation the way its source spells it, without private names.

    Parameters
    ----------
    annotation
        A parameter or return annotation.
    namespace
        The globals of the function, to look a private name up in.
    default
        The parameter's default; a private class in the union is left out only when the default
        is one of its values (a sentinel such as ``UNSET``, which the default column names).
    where
        What a caller writes, for example ``client.tables.create``, named in the error.

    Returns
    -------
    str
        A string annotation (``from __future__ import annotations``) as it is, any other
        through ``inspect.formatannotation``; empty for none. In a string annotation a private
        alias is spelt out (``_TableList`` gives ``list[Table]``), a type variable loses its
        ``_`` (``Page[T]``), and the private class of a sentinel default is left out of its
        union.

    Raises
    ------
    ValueError
        When any other private class is left: the page could not say what a caller passes or
        gets, so it needs a public name in the SDK.
    """
    if annotation is inspect.Parameter.empty:
        return ""
    if not isinstance(annotation, str):
        return inspect.formatannotation(annotation)

    def spell(match: re.Match[str]) -> str:
        """Spell out a private alias; keep any other private name.

        Parameters
        ----------
        match
            A private name.

        Returns
        -------
        str
            The alias's value, or the name.
        """
        value = namespace.get(match.group(0))
        if isinstance(value, TypeVar):
            return match.group(0).lstrip("_")
        return match.group(0) if value is None or isinstance(value, type) else _alias_text(value)

    parts = _union_parts(_PRIVATE_NAME.sub(spell, annotation))
    kept = [
        part
        for part in parts
        if not (_PRIVATE_NAME.fullmatch(part) and type(default) is namespace.get(part))
    ]
    text = " | ".join(kept)
    private = _PRIVATE_NAME.search(text)
    if private is not None:
        raise ValueError(
            f"{where}: {private.group(0)} is private, so the reference cannot say what it is; "
            "give it a public name in the SDK (a class or an alias without `_`), or use a private "
            "class only as the type of a sentinel default"
        )
    return text


def _alias_text(value: object) -> str:
    """Spell a type alias with the plain names of its parts.

    Parameters
    ----------
    value
        A type or generic alias, for example ``list[Table]``.

    Returns
    -------
    str
        For example ``list[Table]`` or ``list[dict[str, Any]]``, without module names.
    """
    origin, args = get_origin(value), get_args(value)
    if origin is not None and args:
        return f"{origin.__name__}[{', '.join(_alias_text(arg) for arg in args)}]"
    return getattr(value, "__name__", repr(value))


def _union_parts(text: str) -> list[str]:
    """Split an annotation at the ``|`` that are outside brackets.

    Parameters
    ----------
    text
        An annotation, for example ``dict[str, int | None] | None``.

    Returns
    -------
    list of str
        The parts of the union, stripped; one part for an annotation that is not a union.
    """
    parts: list[str] = []
    depth = start = 0
    for i, char in enumerate(text):
        depth += {"[": 1, "]": -1}.get(char, 0)
        if char == "|" and depth == 0:
            parts.append(text[start:i].strip())
            start = i + 1
    return [*parts, text[start:].strip()]


def sdk_default(default: object) -> str:
    """Write a parameter's default.

    Parameters
    ----------
    default
        The default value.

    Returns
    -------
    str
        Its ``repr``; a value of a private type, such as a sentinel, by its ``name``, or ``…``
        when it has none.
    """
    if type(default).__name__.startswith("_"):
        name = getattr(default, "name", None)
        return name if isinstance(name, str) else "…"
    return repr(default)


def _parameters(func: Callable[..., Any], *, bound: bool) -> list[inspect.Parameter]:
    """List the parameters a caller passes.

    Parameters
    ----------
    func
        A function.
    bound
        Whether the first parameter (``self`` or ``cls``) is bound, and so left out.

    Returns
    -------
    list of inspect.Parameter
        The parameters in order.
    """
    params = list(inspect.signature(func).parameters.values())
    return params[1:] if bound else params


def format_signature(call: str, func: Callable[..., Any], *, bound: bool) -> str:
    """Write a function's signature the way a caller reads it.

    Parameters
    ----------
    call
        What the caller writes before the parentheses, for example ``client.tables.get``.
    func
        The function.
    bound
        Whether the first parameter (``self`` or ``cls``) is bound, and so left out.

    Returns
    -------
    str
        For example ``client.tables.get(name: str, *, limit: int = 50) -> Table``: annotations
        as the source spells them without private names, ``/`` and ``*`` where the kinds change,
        and a private sentinel default by its name.
    """
    signature = inspect.signature(func)
    namespace = getattr(func, "__globals__", {})
    params = [
        param.replace(
            annotation=(
                param.empty
                if param.annotation is param.empty
                else _Shown(
                    annotation_text(param.annotation, namespace, default=param.default, where=call)
                )
            ),
            default=param.empty
            if param.default is param.empty
            else _Shown(sdk_default(param.default)),
        )
        for param in _parameters(func, bound=bound)
    ]
    returns = signature.return_annotation
    shown = signature.replace(
        parameters=params,
        return_annotation=(
            signature.empty
            if returns is signature.empty
            else _Shown(annotation_text(returns, namespace, where=call))
        ),
    )
    return call + str(shown)


def members(cls: type) -> list[tuple[str, str, Callable[..., Any]]]:
    """List the public methods and properties a class defines, in definition order.

    Parameters
    ----------
    cls
        A class.

    Returns
    -------
    list of tuple
        Each member's name, kind (``method``, ``static``, ``class`` or ``property``) and
        function (a property's getter). The last definition of an overloaded name is the one
        the class holds.
    """
    found: list[tuple[str, str, Callable[..., Any]]] = []
    for name, value in vars(cls).items():
        if name.startswith("_"):
            continue
        if isinstance(value, staticmethod):
            found.append((name, _STATIC, value.__func__))
        elif isinstance(value, classmethod):
            found.append((name, _CLASS, value.__func__))
        elif isinstance(value, property) and value.fget is not None:
            found.append((name, _PROPERTY, value.fget))
        elif inspect.isfunction(value):
            found.append((name, "method", value))
    return found


def _doc_text(doc: NumpyDoc) -> list[str]:
    """Render a docstring's summary and body as paragraphs.

    Parameters
    ----------
    doc
        The parsed docstring.

    Returns
    -------
    list of str
        Markdown lines, each paragraph followed by a blank line.
    """
    lines: list[str] = []
    for part in (doc.summary, doc.body):
        if part:
            lines += [escape_text(paragraphs(part)), ""]
    return lines


def _sdk_param_table(func: Callable[..., Any], doc: NumpyDoc, *, bound: bool) -> list[str]:
    """Render the parameters of a function as a table.

    Parameters
    ----------
    func
        The function.
    doc
        The docstring whose ``Parameters`` section describes them.
    bound
        Whether the first parameter is bound, and so left out.

    Returns
    -------
    list of str
        Markdown lines; empty when the function takes nothing.
    """
    params = _parameters(func, bound=bound)
    if not params:
        return []
    described = {entry.name: entry.text for entry in doc.sections.get("Parameters", [])}
    lines = ["| Name | Type | Default | Description |", "|---|---|---|---|"]
    for param in params:
        stars = {param.VAR_POSITIONAL: "*", param.VAR_KEYWORD: "**"}.get(param.kind, "")
        name = stars + param.name
        if stars:
            default = _ANY_NUMBER
        elif param.default is param.empty:
            default = "required"
        else:
            default = f"`{sdk_default(param.default)}`"
        kind = annotation_text(
            param.annotation, getattr(func, "__globals__", {}), default=param.default
        )
        text = described.get(name) or described.get(param.name) or NOT_DOCUMENTED
        lines.append(
            f"| `{name}` | {cell(f'`{kind}`' if kind else '')} | {cell(default)}"
            f" | {cell(escape_text(text))} |"
        )
    return [*lines, ""]


def _error_name(name: str, package: types.ModuleType, module: str = "") -> str:
    """Name an error the way a user imports it.

    Parameters
    ----------
    name
        The name in a ``Raises`` section.
    package
        The SDK package.
    module
        The documented module of the function, for example ``lakana.ingest.files``; empty for
        any other.

    Returns
    -------
    str
        ``lakana.errors.X`` and an exported bare ``X`` as ``lakana.X``; a bare ``X`` that the
        documented module or a package above it below ``lakana`` lists in ``__all__`` by that
        module (``lakana.ingest.UsageError``); anything else, such as a builtin error, as it is.
    """
    prefix = f"{package.__name__}.errors."
    if name.startswith(prefix):
        return f"{package.__name__}.{name.removeprefix(prefix)}"
    parts = module.split(".")
    for end in range(len(parts), 1, -1):
        home = sys.modules.get(".".join(parts[:end]))
        if home is not None and name in getattr(home, "__all__", ()):
            return f"{home.__name__}.{name}"
    return f"{package.__name__}.{name}" if name in package.__all__ else name


def _render_member(
    call: str,
    kind: str,
    func: Callable[..., Any],
    package: types.ModuleType,
    level: int,
    *,
    module: str = "",
    also: Sequence[str] = (),
) -> list[str]:
    """Render one method or property.

    Parameters
    ----------
    call
        What a caller writes, for example ``client.tables.get``.
    kind
        ``method``, ``static``, ``class`` or ``property``.
    func
        The function, or a property's getter.
    package
        The SDK package, to name the errors.
    level
        The heading level.
    module
        The documented module the function is read from, to name its errors; empty for none.
    also
        The other names of the same function, such as ``lakana.ml.log_metrics``.

    Returns
    -------
    list of str
        Markdown lines: the heading, the signature, a deprecated name's notice, the text, the
        parameters, what it returns or yields, and the errors. A deprecated alias is described
        by the function it calls.
    """
    marker = getattr(func, DEPRECATED_ATTR, None)
    func = inspect.unwrap(func)
    doc = parse_numpydoc(func.__doc__)
    lines = [f"{'#' * level} `{call}`", ""]
    if kind == _PROPERTY:
        returns = annotation_text(
            inspect.signature(func).return_annotation,
            getattr(func, "__globals__", {}),
            where=call,
        )
        lines += [f"Read-only attribute: `{returns}`" if returns else "Read-only attribute.", ""]
        return lines + _doc_text(doc)
    bound = kind != _STATIC
    if also:
        lines += ["Also " + ", ".join(f"`{name}`" for name in also) + ".", ""]
    lines += [f"Signature: `{format_signature(call, func, bound=bound)}`", ""]
    if marker is not None:
        lines += [
            f"**Deprecated** since {marker['since']}, removed in {marker['removed_in']}: use"
            f" `{marker['instead']}`.",
            "",
        ]
    lines += _doc_text(doc)
    lines += _sdk_param_table(func, doc, bound=bound)
    for section in ("Returns", "Yields"):
        for entry in doc.sections.get(section, []):
            lines += [escape_text(f"{section}: `{entry.name}`. {entry.text}"), ""]
    raises = doc.sections.get("Raises", [])
    if raises:
        lines += ["| Error | When |", "|---|---|"]
        lines += [
            f"| `{_error_name(e.name, package, module)}` | {cell(escape_text(e.text))} |"
            for e in raises
        ]
        lines.append("")
    return lines


def _constructor(call: str, cls: type, doc: NumpyDoc) -> list[str]:
    """Render how a class is built: its signature and the table of its parameters.

    Parameters
    ----------
    call
        What a caller writes, for example ``lakana.Client``.
    cls
        The class.
    doc
        The class docstring, whose ``Parameters`` section describes the constructor.

    Returns
    -------
    list of str
        Markdown lines.
    """
    signature = format_signature(call, cls.__init__, bound=True).removesuffix(" -> None")
    return [f"Signature: `{signature}`", "", *_sdk_param_table(cls.__init__, doc, bound=True)]


def _render_error(name: str, cls: type, base: str) -> list[str]:
    """Render one error: its base class, its text and how it is built.

    Parameters
    ----------
    name
        Its full name, for example ``lakana.NotFound``.
    cls
        The error.
    base
        The name of its nearest documented base class.

    Returns
    -------
    list of str
        Markdown lines.
    """
    doc = parse_numpydoc(cls.__doc__)
    lines = [f"## `{name}`", "", f"Subclass of `{base}`.", "", *_doc_text(doc)]
    return lines + _constructor(name, cls, doc) if "__init__" in vars(cls) else lines


def sdk_stem(module: str) -> str:
    """Name the page of a module.

    Parameters
    ----------
    module
        A dotted module name, for example ``lakana.resources.ci_trust_rules``.

    Returns
    -------
    str
        Its last part with ``-`` for ``_``, for example ``ci-trust-rules``.
    """
    return module.rpartition(".")[2].replace("_", "-")


def _add_page(pages: dict[str, str], path: str, text: str) -> None:
    """Add a page, refusing a path that is already taken.

    Parameters
    ----------
    pages
        The pages so far, added to.
    path
        The page's site-relative path.
    text
        The page.

    Raises
    ------
    ValueError
        When two parts of the SDK give the same page.
    """
    if path in pages:
        raise ValueError(
            f"two parts of the SDK give the same page {path}; rename the module of one of them"
        )
    pages[path] = text


def _index_row(
    name: str,
    obj: object,
    package: types.ModuleType,
    client_cls: type,
    data: Collection[type] = (),
) -> tuple[str, str]:
    """Say what kind of name an export is and which page documents it.

    Parameters
    ----------
    name
        The exported name.
    obj
        What it names.
    package
        The SDK package.
    client_cls
        The client class.
    data
        The classes on the data classes page.

    Returns
    -------
    tuple of str
        The kind (``class``, ``error``, ``function``, ``type alias``, ``version text`` or
        ``value``) and a link to its page, the value of a type alias, or empty.
    """
    if obj is client_cls:
        return _CLASS, "[The client](client.md)"
    if isinstance(obj, type):
        if issubclass(obj, BaseException):
            return "error", "[Errors](errors.md)"
        return _CLASS, f"[Data classes]({DATA_CLASSES}.md)" if obj in data else ""
    if inspect.isfunction(obj):
        stem = sdk_stem(obj.__module__)
        return "function", f"[{title_from_slug(stem)}]({stem}.md)"
    if get_origin(obj) is not None:  # a type alias such as Literal["csv", "xlsx"]
        return "type alias", f"`{_alias_text(obj)}`"
    return ("version text" if name == "__version__" else "value"), ""


_NAME = re.compile(r"(?<![\w.])[A-Za-z_]\w*(?:\.\w+)*")
"""A name in an annotation, dotted or not: ``Table``, ``pa.Schema``."""
_QUOTED = re.compile(r"(['\"]).*?\1")
"""A string in an annotation, such as a `Literal` value, which names no class."""


def _classes_of(value: object) -> list[type]:
    """List the classes a type or a type alias names.

    Parameters
    ----------
    value
        A class, a generic alias such as ``list[Table]``, or anything else.

    Returns
    -------
    list of type
        The class itself, or the classes of the alias's arguments; empty for anything else.
    """
    if get_origin(value) is None:
        return [value] if isinstance(value, type) else []
    return [cls for arg in get_args(value) for cls in _classes_of(arg)]


def _classes_in(annotation: object, namespace: Mapping[str, Any]) -> list[type]:
    """List the classes an annotation names.

    Parameters
    ----------
    annotation
        A string annotation (``from __future__ import annotations``), or anything else.
    namespace
        The globals the names are looked up in.

    Returns
    -------
    list of type
        Each class a name of the annotation resolves to, through private aliases; a name that
        does not resolve, such as one imported only for type checking, names none.
    """
    if not isinstance(annotation, str):
        return _classes_of(annotation)
    found: list[type] = []
    for match in _NAME.finditer(_QUOTED.sub("", annotation)):
        first, *rest = match.group(0).split(".")
        value = namespace.get(first)
        for part in rest:
            value = getattr(value, part, None)
        found += _classes_of(value)
    return found


def _named_classes(func: Callable[..., Any]) -> list[type]:
    """List the classes a function's parameters and answer name.

    Parameters
    ----------
    func
        A function, or a property's getter.

    Returns
    -------
    list of type
        In the order of the signature, the answer last.
    """
    func = inspect.unwrap(func)
    signature = inspect.signature(func)
    namespace = getattr(func, "__globals__", {})
    annotations = [p.annotation for p in signature.parameters.values()]
    return [
        cls
        for annotation in [*annotations, signature.return_annotation]
        if annotation is not inspect.Parameter.empty
        for cls in _classes_in(annotation, namespace)
    ]


def fields_of(cls: type) -> list[dataclasses.Field[Any]]:
    """List the fields of a data class.

    Parameters
    ----------
    cls
        A class.

    Returns
    -------
    list of dataclasses.Field
        Its fields; empty for a class that is no data class.
    """
    return list(dataclasses.fields(cls)) if dataclasses.is_dataclass(cls) else []


def field_type(cls: type, field: dataclasses.Field[Any]) -> object:
    """Give the annotation of a field, as the class has it.

    Parameters
    ----------
    cls
        A data class.
    field
        One of its fields, maybe inherited.

    Returns
    -------
    object
        The annotation; in a subclass of a generic class with the type it chose for the type
        variable: ``items`` of ``class OrphanPage(Page[Orphan])`` is a ``list[Orphan]``.
    """
    if not isinstance(field.type, str):
        return field.type
    chosen = {
        variable.__name__: arg.__name__
        for base in getattr(cls, "__orig_bases__", ())
        for variable, arg in zip(
            getattr(get_origin(base), "__parameters__", ()), get_args(base), strict=False
        )
        if isinstance(arg, type)
    }
    return _PRIVATE_NAME.sub(lambda m: chosen.get(m.group(0), m.group(0)), field.type)


def class_namespace(cls: type) -> Mapping[str, Any]:
    """Give the globals of a class's module, where its string annotations are looked up.

    Parameters
    ----------
    cls
        A class.

    Returns
    -------
    Mapping
        The module's namespace; empty for a class whose module is not loaded.
    """
    return getattr(sys.modules.get(cls.__module__), "__dict__", {})


def _classes_of_class(cls: type) -> list[type]:
    """List the classes a class's fields, constructor and members name.

    Parameters
    ----------
    cls
        A class.

    Returns
    -------
    list of type
        The classes of its fields, of its own constructor (a class that is no data class) and
        of its members' signatures.
    """
    namespace = class_namespace(cls)
    found = [c for f in fields_of(cls) for c in _classes_in(field_type(cls, f), namespace)]
    if not dataclasses.is_dataclass(cls) and "__init__" in vars(cls):
        found += _named_classes(cls.__init__)
    return found + [c for _, _, func in members(cls) for c in _named_classes(func)]


def data_classes(start: Sequence[type], *, home: str, documented: Collection[type]) -> list[type]:
    """Find the classes the reference names but documents nowhere else.

    Parameters
    ----------
    start
        The classes the documented signatures and attributes name.
    home
        The top-level package of the SDK, for example ``lakana``; a class from anywhere else
        (``datetime``, ``pyarrow``) is not the SDK's to document.
    documented
        The classes with a page of their own: the exports, the client, the resources.

    Returns
    -------
    list of type
        Every public class of the SDK that is no error, named by `start` or, in turn, by the
        fields and members of one found, sorted by name.

    Raises
    ------
    ValueError
        When two of them have the same name, which would give one heading to both.
    """
    found: dict[type, None] = {}
    queue = list(start)
    while queue:
        cls = queue.pop(0)
        if (
            cls in found
            or cls in documented
            or cls.__name__.startswith("_")
            or cls.__module__.partition(".")[0] != home
            or issubclass(cls, BaseException)
        ):
            continue
        found[cls] = None
        namespace = class_namespace(cls)
        queue += [c for f in fields_of(cls) for c in _classes_in(field_type(cls, f), namespace)]
        queue += [c for _, _, func in members(cls) for c in _named_classes(func)]
    names: dict[str, type] = {}
    for cls in found:
        other = names.setdefault(cls.__name__, cls)
        if other is not cls:
            raise ValueError(
                f"{other.__module__}.{other.__name__} and {cls.__module__}.{cls.__name__} would "
                f"share the heading `{cls.__name__}` on {SDK_DIR}/{DATA_CLASSES}.md; rename one"
            )
    return sorted(found, key=lambda cls: cls.__name__)


def import_path(
    cls: type,
    exported: Mapping[type, str],
    package: str,
    types_module: Mapping[type, str] | None = None,
) -> str | None:
    """Name the public path a class is imported by.

    Parameters
    ----------
    cls
        A class.
    exported
        The package's exported classes, by their exported name.
    package
        The package's name, for example ``lakana``.
    types_module
        The full names of the classes the types module exports (``lakana.types.Run``).

    Returns
    -------
    str or None
        ``lakana.X`` for an export, ``lakana.types.X`` for a class of the types module,
        ``module.X`` for a class of a module with a public name
        (``lakana.resources.tables.ArrowSchemaLike``), and ``None`` for a class only a private
        module holds, which a program reads from what a method returns.
    """
    if cls in exported:
        return f"{package}.{exported[cls]}"
    if types_module and cls in types_module:
        return types_module[cls]
    if any(part.startswith("_") for part in cls.__module__.split(".")):
        return None
    return f"{cls.__module__}.{cls.__name__}"


def _render_data_class(
    cls: type,
    package: types.ModuleType,
    exported: Mapping[type, str] | None = None,
    *,
    types_module: Mapping[type, str] | None = None,
    name: str = "",
    also: Sequence[str] = (),
) -> list[str]:
    """Render one data class: where it is imported from, its text, its fields and its members.

    Parameters
    ----------
    cls
        The class.
    package
        The SDK package, to name the errors its members raise.
    exported
        The package's exported classes, by their exported name.
    types_module
        The full names of the classes the types module exports.
    name
        The full name of a class of a documented module (``lakana.ingest.rest.PageNumber``),
        its heading, which also says where it is imported from; empty for a data class, headed
        by its bare name. A class of a documented module with a constructor of its own shows
        it.
    also
        The other names of the class, such as ``lakana.ml.Model``.

    Returns
    -------
    list of str
        Markdown lines; an enumeration also lists its values.
    """
    doc = parse_numpydoc(cls.__doc__)
    heading = name or cls.__name__
    lines = [f"## `{heading}`", ""]
    path = None if name else import_path(cls, exported or {}, package.__name__, types_module)
    if path is not None:
        lines += [f"Import: `{path}`", ""]
    if also:
        lines += ["Also " + ", ".join(f"`{other}`" for other in also) + ".", ""]
    lines += _doc_text(doc)
    if issubclass(cls, enum.Enum):
        values = ", ".join(f"`{member.value!r}`" for member in cls)
        lines += [f"Values: {values}", ""]
    fields = fields_of(cls)
    if fields:
        described = {
            entry.name: entry.text
            for base in reversed(cls.__mro__)  # a field a subclass adds is described there
            for section in ("Parameters", "Attributes")
            for entry in parse_numpydoc(base.__doc__).sections.get(section, [])
        }
        namespace = class_namespace(cls)
        lines += ["| Field | Type | Description |", "|---|---|---|"]
        for f in fields:
            kind = annotation_text(
                field_type(cls, f), namespace, default=f.default, where=f"{cls.__name__}.{f.name}"
            )
            text = described.get(f.name) or NOT_DOCUMENTED
            lines.append(f"| `{f.name}` | {cell(f'`{kind}`')} | {cell(escape_text(text))} |")
        lines.append("")
    elif name and "__init__" in vars(cls):
        lines += _constructor(name, cls, doc)
    module = name.rpartition(".")[0]
    for member, kind, func in members(cls):
        lines += _render_member(f"{heading}.{member}", kind, func, package, 3, module=module)
    return lines


@dataclass(frozen=True)
class SdkApi:
    """What the SDK reference documents: the public API of the SDK.

    Parameters
    ----------
    exported
        Each name the package exports and what it names, in ``__all__``'s order.
    public
        The exported classes, by their exported name.
    errors
        The exported errors and their names.
    functions
        The exported functions and their names, by the page of their module.
    modules
        The client's resources, by the page of their module; a resource's own resources
        (``models.versions``) follow it.
    attributes
        The client's annotated attributes that are no resources.
    classes
        The data classes: every class the documented signatures and fields name that has no
        page of its own, sorted by name.
    module_functions
        The functions of the documented modules (`DOCUMENTED_MODULES`), each by its full name
        (``lakana.ingest.files.read``), in the modules' order and their ``__all__``'s.
    module_classes
        The classes of the documented modules that are no errors, each by its full name
        (``lakana.ingest.rest.PageNumber``); each is documented on its module's page.
    module_aliases
        Each name of a documented module that the package exports too, and the exported name
        (``lakana.ml.log_metrics``, ``lakana.log_metrics``); it is documented there.
    module_errors
        The errors of the documented modules, each by its full name
        (``lakana.ingest.UsageError``).
    module_values
        The constants of the documented modules, each by its full name
        (``lakana.ingest.files.SOURCE_MODIFIED``), its value and its docstring.
    types
        The data classes the types module exports, each with its full name there
        (``lakana.types.Run``).
    """

    exported: list[tuple[str, Any]]
    public: dict[type, str]
    errors: list[tuple[str, type]]
    functions: dict[str, list[tuple[str, Callable[..., Any]]]]
    modules: dict[str, list[SdkResource]]
    attributes: list[ClientAttribute]
    classes: list[type]
    module_functions: list[tuple[str, Callable[..., Any]]] = dataclasses.field(default_factory=list)
    module_classes: list[tuple[str, type]] = dataclasses.field(default_factory=list)
    module_aliases: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    module_errors: list[tuple[str, type]] = dataclasses.field(default_factory=list)
    module_values: list[tuple[str, object, str]] = dataclasses.field(default_factory=list)
    types: dict[type, str] = dataclasses.field(default_factory=dict)

    def base_name(self, error: type, package: str) -> str:
        """Name the nearest documented base class of an error.

        Parameters
        ----------
        error
            An error the reference documents.
        package
            The package's name, for example ``lakana``.

        Returns
        -------
        str
            ``lakana.LakanaError``, ``lakana.ingest.IngestError``, or a builtin's bare name.
        """
        names = {cls: f"{package}.{name}" for cls, name in self.public.items()}
        names |= {cls: path for path, cls in self.module_errors}
        base = next(b for b in error.__mro__[1:] if b in names or b.__module__ == "builtins")
        return names.get(base, base.__name__)


def module_page(path: str) -> str:
    """Name the page of a documented module's function.

    Parameters
    ----------
    path
        The function's full name, for example ``lakana.ingest.files.read``.

    Returns
    -------
    str
        The part below the package, with ``-`` for ``_``: ``ingest``, ``ml``. A function the
        package also exports is on that page, beside the export.
    """
    return path.split(".")[1].replace("_", "-")


def _module_names(modules: Sequence[str]) -> list[tuple[str, Any]]:
    """List what the documented modules promise.

    Parameters
    ----------
    modules
        The dotted names of the modules.

    Returns
    -------
    list of tuple
        Each name a module lists in ``__all__``, by its full name, and what it names; a module
        it lists (``lakana.ingest.files``) is left out, being documented itself or not at all.

    Raises
    ------
    ValueError
        When a module has no ``__all__``: the reference could not tell its public names from
        its helpers.
    """
    found: list[tuple[str, Any]] = []
    for name in modules:
        module = importlib.import_module(name)
        names = getattr(module, "__all__", None)
        if names is None:
            raise ValueError(
                f"{name} has no __all__; list the names it promises there, so the reference "
                "documents those and not its helpers"
            )
        found += [
            (f"{name}.{attr}", getattr(module, attr))
            for attr in names
            if not isinstance(getattr(module, attr), types.ModuleType)
        ]
    return found


def sdk_api(
    package: types.ModuleType,
    client_cls: type,
    resources_package: str,
    modules: Sequence[str] = (),
    types_module: str = "",
) -> SdkApi:
    """Find what the SDK reference documents, which is what the SDK promises (D1).

    Parameters
    ----------
    package
        The SDK package; its ``__all__`` is what it exports.
    client_cls
        The client class, one of the exports.
    resources_package
        The dotted name of the package of the resource classes.
    modules
        The documented modules whose functions the reference documents too, such as
        `DOCUMENTED_MODULES`; each lists its public names in ``__all__``.
    types_module
        The dotted name of the module that exports the data classes (`TYPES_MODULE`), or empty.

    Returns
    -------
    SdkApi
        The exports, the client's resources and attributes, the documented modules' names and
        the data classes.

    Raises
    ------
    ValueError
        When a documented module has no ``__all__`` or lists a constant without a docstring, so
        that the reference could not document what it promises; or when the types module does
        not export exactly the data classes.
    """
    exported = [(name, getattr(package, name)) for name in package.__all__]
    public = {obj: name for name, obj in exported if isinstance(obj, type)}
    errors = [(n, o) for n, o in exported if isinstance(o, type) and issubclass(o, BaseException)]
    functions: dict[str, list[tuple[str, Callable[..., Any]]]] = {}
    for name, obj in exported:
        if inspect.isfunction(obj):
            functions.setdefault(sdk_stem(obj.__module__), []).append((name, obj))
    module_names = _module_names(modules)
    pages: dict[str, list[SdkResource]] = {}
    for resource in client_resources(client_cls, resources_package):
        page = pages.setdefault(sdk_stem(resource.cls.__module__), [])
        # A resource's own resources (`client.models.versions`, and theirs:
        # `client.models.ab_tests.runs`) follow it on its page, each after its parent.
        found = [resource]
        while found:
            current = found.pop(0)
            page.append(current)
            found[:0] = [
                SdkResource(f"{current.attribute}.{sub.attribute}", sub.cls, sub.note)
                for sub in client_resources(current.cls, resources_package)
            ]

    exported_ids = {id(obj): f"{package.__name__}.{name}" for name, obj in exported}
    aliases = [
        (path, exported_ids[id(obj)]) for path, obj in module_names if id(obj) in exported_ids
    ]
    own = [(path, obj) for path, obj in module_names if id(obj) not in exported_ids]
    module_functions: list[tuple[str, Callable[..., Any]]] = [
        (path, obj) for path, obj in own if inspect.isfunction(obj)
    ]
    module_classes: list[tuple[str, type]] = [
        (path, obj)
        for path, obj in own
        if isinstance(obj, type) and not issubclass(obj, BaseException)
    ]
    module_errors: list[tuple[str, type]] = [
        (path, obj) for path, obj in own if isinstance(obj, type) and issubclass(obj, BaseException)
    ]
    documented_names = {path for path, _ in [*module_functions, *module_classes, *module_errors]}
    module_values: list[tuple[str, object, str]] = []
    for path, obj in own:
        if path in documented_names:
            continue
        module, _, name = path.rpartition(".")
        note = value_note(sys.modules[module], name)
        if not note:
            raise ValueError(
                f"{path} is listed in __all__, but has no docstring below its assignment: a "
                "listed name is promised, so the reference must say what it is. Write one, or "
                "leave the name out of __all__."
            )
        module_values.append((path, obj, note))
    attributes = client_attributes(client_cls)
    client_namespace = vars(sys.modules[client_cls.__module__])
    named = [
        *(c for _, func in module_functions for c in _named_classes(func)),
        *(c for _, cls in module_classes for c in _classes_of_class(cls)),
        *(o for _, o in exported if isinstance(o, type) and o is not client_cls),
        *(c for a in attributes for c in _classes_in(a.annotation, client_namespace)),
        *(c for _, _, func in members(client_cls) for c in _named_classes(func)),
        *(c for funcs in functions.values() for _, func in funcs for c in _named_classes(func)),
        *(
            c
            for resources in pages.values()
            for resource in resources
            for _, _, func in members(resource.cls)
            for c in _named_classes(func)
        ),
    ]
    # An exported error has the errors page, the client its own; any other exported class is a
    # data class like the rest.
    documented = {
        *(o for _, o in errors),
        client_cls,
        *(r.cls for rs in pages.values() for r in rs),
        *(cls for _, cls in module_classes),
    }
    home = client_cls.__module__.partition(".")[0]
    classes = data_classes(named, home=home, documented=documented)
    typed = _types_exports(types_module, classes) if types_module else {}
    aliases += [
        (path, f"{package.__name__}.{public[cls]}") for cls, path in typed.items() if cls in public
    ]
    return SdkApi(
        exported,
        public,
        errors,
        functions,
        pages,
        attributes,
        classes,
        module_functions,
        module_classes,
        aliases,
        module_errors,
        module_values,
        typed,
    )


def _types_exports(module: str, classes: Sequence[type]) -> dict[type, str]:
    """Read the types module, which must export exactly the data classes.

    Parameters
    ----------
    module
        Its dotted name.
    classes
        The data classes of the reference.

    Returns
    -------
    dict of type to str
        Each class's full name there.

    Raises
    ------
    ValueError
        Naming the classes it lacks or has too many.
    """
    exports = {obj: path for path, obj in _module_names([module])}
    missing = sorted(cls.__name__ for cls in classes if cls not in exports)
    surplus = sorted(path for obj, path in exports.items() if obj not in classes)
    if missing or surplus:
        raise ValueError(
            f"{module} exports every data class of the reference and nothing else. Add: "
            f"{', '.join(missing) or 'nothing'}. Remove: {', '.join(surplus) or 'nothing'}."
        )
    return exports


def render_sdk_pages(
    package: types.ModuleType,
    client_cls: type,
    resources_package: str,
    modules: Sequence[str] = (),
    types_module: str = "",
) -> dict[str, str]:
    """Render the Python SDK reference from the docstrings of the package.

    Parameters
    ----------
    package
        The SDK package; its ``__all__`` is what it exports.
    client_cls
        The client class, one of the exports.
    resources_package
        The dotted name of the package of the resource classes.
    modules
        The documented modules whose names are documented too (`DOCUMENTED_MODULES`).
    types_module
        The dotted name of the module that exports the data classes (`TYPES_MODULE`), or empty.

    Returns
    -------
    dict of str to str
        Each page by site-relative path: ``reference/sdk/index.md``, ``client.md``,
        ``errors.md``, one page per module of the exported functions and per documented module
        (`module_page`), then one page per module of the client's resources, in the client's
        order.

    Raises
    ------
    ValueError
        When two modules give the same page.
    """
    pkg = package.__name__
    source = f"the docstrings of the {pkg} package"
    api = sdk_api(package, client_cls, resources_package, modules, types_module)
    exported, functions, resource_pages = api.exported, api.functions, api.modules
    also: dict[str, list[str]] = {}
    for path, name in api.module_aliases:
        also.setdefault(name, []).append(path)
    module_pages: dict[str, list[tuple[str, Any]]] = {}
    values = [(path, value) for path, value, _ in api.module_values]
    module_names = [*api.module_functions, *api.module_classes, *values, *api.module_errors]
    for path, obj in module_names:
        module_pages.setdefault(module_page(path), []).append((path, obj))
    public, errors, attributes, classes = api.public, api.errors, api.attributes, api.classes
    client_name = next(name for name, obj in exported if obj is client_cls)
    client_namespace = vars(sys.modules[client_cls.__module__])

    index = [
        "# Python SDK reference",
        "",
        f"Every name the `{pkg}` package exports and every resource of its client, with the"
        " methods a program calls, written from the docstrings of the code.",
        "",
        *_doc_text(NumpyDoc("", parse_numpydoc(package.__doc__).body, {})),
        "## Exported names",
        "",
        "| Name | Kind | Page |",
        "|---|---|---|",
    ]
    for name, obj in exported:
        kind, link = _index_row(name, obj, package, client_cls, classes)
        index.append(f"| `{pkg}.{name}` | {kind} | {link} |")
    if module_pages or also:
        index += [
            "",
            "## Names of the documented modules",
            "",
            "| Name | Kind | Page |",
            "|---|---|---|",
        ]
        for path, obj in module_names:
            stem = module_page(path)
            kind = _index_row(path, obj, package, client_cls)[0]
            index.append(f"| `{path}` | {kind} | [{title_from_slug(stem)}]({stem}.md) |")
        for path, name in api.module_aliases:
            obj = getattr(package, name.rpartition(".")[2])
            kind, link = _index_row(name, obj, package, client_cls, classes)
            index.append(f"| `{path}` | {kind}, also `{name}` | {link} |")
    index += [
        "",
        "## Resources of the client",
        "",
        "| Attribute | Page | Description |",
        "|---|---|---|",
    ]
    for stem, resources in resource_pages.items():
        for resource in resources:
            summary = parse_numpydoc(resource.cls.__doc__).summary
            index.append(
                f"| `client.{resource.attribute}` | [{title_from_slug(stem)}]({stem}.md)"
                f" | {cell(escape_text(summary))} |"
            )
    if classes:
        index += [
            "",
            "## Data classes",
            "",
            f"[Data classes](data-classes.md): the {len(classes)} classes the methods return or"
            " take besides plain values, with their fields.",
        ]

    client_doc = parse_numpydoc(client_cls.__doc__)
    call = f"{pkg}.{client_name}"
    client = [
        "# Python SDK: The client",
        "",
        *_doc_text(client_doc),
        *_constructor(call, client_cls, client_doc),
        "Each resource of the client has its page in the [Python SDK reference](index.md).",
        "",
    ]
    for attribute in attributes:
        shown = annotation_text(attribute.annotation, client_namespace, where=attribute.name)
        client += [f"## `client.{attribute.name}`", "", f"Attribute: `{shown}`", ""]
        if attribute.note:
            client += [escape_text(paragraphs(attribute.note)), ""]
    for name, kind, func in members(client_cls):
        prefix = call if kind in {_CLASS, _STATIC} else "client"
        client += _render_member(f"{prefix}.{name}", kind, func, package, 2)

    error_page = [
        "# Python SDK: Errors",
        "",
        f"The errors the `{pkg}` package exports and what each means; each method of the client"
        " names the ones it raises.",
        "",
    ]
    for name, cls in errors:
        error_page += _render_error(f"{pkg}.{name}", cls, api.base_name(cls, pkg))

    part_of = "Part of the [Python SDK reference](index.md)."
    if classes:
        part_of += " The classes its methods return are in [Data classes](data-classes.md)."
    pages: dict[str, str] = {}
    _add_page(pages, f"{SDK_DIR}/index.md", render_page(index, source))
    _add_page(pages, f"{SDK_DIR}/client.md", render_page(client, source))
    _add_page(pages, f"{SDK_DIR}/errors.md", render_page(error_page, source))
    if classes:
        data_page = [
            "# Python SDK: Data classes",
            "",
            "What the methods of the client return, and take besides plain values: each class"
            " with its fields, by name. Part of the [Python SDK reference](index.md). The import"
            f" line is the name to import a class by, for an annotation or a comparison:"
            f" `{types_module or pkg}` has every one of them.",
            "",
        ]
        for cls in classes:
            exported_as = f"{pkg}.{public[cls]}" if cls in public else ""
            data_page += _render_data_class(
                cls, package, public, types_module=api.types, also=also.get(exported_as, [])
            )
        _add_page(pages, f"{SDK_DIR}/{DATA_CLASSES}.md", render_page(data_page, source))
    notes = {path: note for path, _, note in api.module_values}
    for stem in dict.fromkeys([*functions, *module_pages]):
        lines = [
            f"# Python SDK: {title_from_slug(stem)}",
            "",
            part_of,
            "",
        ]
        for name, func in functions.get(stem, []):
            call = f"{pkg}.{name}"
            lines += _render_member(call, _STATIC, func, package, 2, also=also.get(call, []))
        for path, obj in module_pages.get(stem, []):
            if path in notes:
                lines += [f"## `{path}`", "", f"Value: `{obj!r}`", ""]
                lines += [escape_text(paragraphs(notes[path])), ""]
            elif isinstance(obj, type) and issubclass(obj, BaseException):
                lines += _render_error(path, obj, api.base_name(obj, pkg))
            elif isinstance(obj, type):
                lines += _render_data_class(obj, package, name=path)
            else:
                module = path.rpartition(".")[0]
                lines += _render_member(path, _STATIC, obj, package, 2, module=module)
        _add_page(pages, f"{SDK_DIR}/{stem}.md", render_page(lines, source))
    for stem, resources in resource_pages.items():
        lines = [
            f"# Python SDK: {title_from_slug(stem)}",
            "",
            part_of,
            "",
        ]
        for resource in resources:
            lines += [f"## `client.{resource.attribute}`", ""]
            if resource.note:
                lines += [escape_text(paragraphs(resource.note)), ""]
            lines += _doc_text(parse_numpydoc(resource.cls.__doc__))
            for name, kind, func in members(resource.cls):
                lines += _render_member(
                    f"client.{resource.attribute}.{name}", kind, func, package, 3
                )
        _add_page(pages, f"{SDK_DIR}/{stem}.md", render_page(lines, source))
    return pages
