"""The Python SDK reference, written from the docstrings of the ``lakana`` package."""

from __future__ import annotations

import ast
import inspect
import re
import sys
import textwrap
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, get_args, get_origin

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
    """Find the resources a client's constructor sets.

    A resource is a public attribute the constructor sets to an instance of a class from the
    resources package.

    Parameters
    ----------
    client_cls
        The client class.
    package
        The dotted name of the resources package, for example ``lakana.resources``.

    Returns
    -------
    list of SdkResource
        The resources in the order the constructor sets them.
    """
    module = sys.modules[client_cls.__module__]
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
        cls = getattr(module, call.func.id, None)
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


def _annotation_text(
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
        alias is spelt out (``_TableList`` gives ``list[Table]``), and the private class of a
        sentinel default is left out of its union.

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


def _sdk_default(default: object) -> str:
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
                    _annotation_text(param.annotation, namespace, default=param.default, where=call)
                )
            ),
            default=param.empty
            if param.default is param.empty
            else _Shown(_sdk_default(param.default)),
        )
        for param in _parameters(func, bound=bound)
    ]
    returns = signature.return_annotation
    shown = signature.replace(
        parameters=params,
        return_annotation=(
            signature.empty
            if returns is signature.empty
            else _Shown(_annotation_text(returns, namespace, where=call))
        ),
    )
    return call + str(shown)


def _members(cls: type) -> list[tuple[str, str, Callable[..., Any]]]:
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
            default = f"`{_sdk_default(param.default)}`"
        kind = _annotation_text(
            param.annotation, getattr(func, "__globals__", {}), default=param.default
        )
        text = described.get(name) or described.get(param.name) or NOT_DOCUMENTED
        lines.append(
            f"| `{name}` | {cell(f'`{kind}`' if kind else '')} | {cell(default)}"
            f" | {cell(escape_text(text))} |"
        )
    return [*lines, ""]


def _error_name(name: str, package: types.ModuleType) -> str:
    """Name an error the way a user imports it.

    Parameters
    ----------
    name
        The name in a ``Raises`` section.
    package
        The SDK package.

    Returns
    -------
    str
        ``lakana.errors.X`` and an exported bare ``X`` as ``lakana.X``; anything else, such as
        a builtin error, as it is.
    """
    prefix = f"{package.__name__}.errors."
    if name.startswith(prefix):
        return f"{package.__name__}.{name.removeprefix(prefix)}"
    return f"{package.__name__}.{name}" if name in package.__all__ else name


def _render_member(
    call: str, kind: str, func: Callable[..., Any], package: types.ModuleType, level: int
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

    Returns
    -------
    list of str
        Markdown lines: the heading, the signature, the text, the parameters, what it returns
        or yields, and the errors.
    """
    doc = parse_numpydoc(func.__doc__)
    lines = [f"{'#' * level} `{call}`", ""]
    if kind == _PROPERTY:
        returns = _annotation_text(
            inspect.signature(func).return_annotation,
            getattr(func, "__globals__", {}),
            where=call,
        )
        lines += [f"Read-only attribute: `{returns}`" if returns else "Read-only attribute.", ""]
        return lines + _doc_text(doc)
    bound = kind != _STATIC
    lines += [f"Signature: `{format_signature(call, func, bound=bound)}`", "", *_doc_text(doc)]
    lines += _sdk_param_table(func, doc, bound=bound)
    for section in ("Returns", "Yields"):
        for entry in doc.sections.get(section, []):
            lines += [escape_text(f"{section}: `{entry.name}`. {entry.text}"), ""]
    raises = doc.sections.get("Raises", [])
    if raises:
        lines += ["| Error | When |", "|---|---|"]
        lines += [
            f"| `{_error_name(e.name, package)}` | {cell(escape_text(e.text))} |" for e in raises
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
    name: str, obj: object, package: types.ModuleType, client_cls: type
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

    Returns
    -------
    tuple of str
        The kind (``class``, ``error``, ``function``, ``version text`` or ``value``) and a
        link to its page, or empty.
    """
    if obj is client_cls:
        return _CLASS, "[The client](client.md)"
    if isinstance(obj, type):
        return ("error", "[Errors](errors.md)") if issubclass(obj, BaseException) else (_CLASS, "")
    if inspect.isfunction(obj):
        stem = sdk_stem(obj.__module__)
        return "function", f"[{title_from_slug(stem)}]({stem}.md)"
    return ("version text" if name == "__version__" else "value"), ""


def render_sdk_pages(
    package: types.ModuleType, client_cls: type, resources_package: str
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

    Returns
    -------
    dict of str to str
        Each page by site-relative path: ``reference/sdk/index.md``, ``client.md``,
        ``errors.md``, one page per module of the exported functions, then one page per module
        of the client's resources, in the client's order.

    Raises
    ------
    ValueError
        When two modules give the same page.
    """
    pkg = package.__name__
    source = f"the docstrings of the {pkg} package"
    exported = [(name, getattr(package, name)) for name in package.__all__]
    client_name = next(name for name, obj in exported if obj is client_cls)
    public = {obj: name for name, obj in exported if isinstance(obj, type)}
    errors = [(n, o) for n, o in exported if isinstance(o, type) and issubclass(o, BaseException)]
    functions: dict[str, list[tuple[str, Callable[..., Any]]]] = {}
    for name, obj in exported:
        if inspect.isfunction(obj):
            functions.setdefault(sdk_stem(obj.__module__), []).append((name, obj))
    modules: dict[str, list[SdkResource]] = {}
    for resource in client_resources(client_cls, resources_package):
        modules.setdefault(sdk_stem(resource.cls.__module__), []).append(resource)

    index = [
        "# Python SDK reference",
        "",
        f"Every name the `{pkg}` package exports and every resource of its client, with the"
        " methods a program calls, written from the docstrings of the code.",
        "",
        "## Exported names",
        "",
        "| Name | Kind | Page |",
        "|---|---|---|",
    ]
    for name, obj in exported:
        kind, link = _index_row(name, obj, package, client_cls)
        index.append(f"| `{pkg}.{name}` | {kind} | {link} |")
    index += [
        "",
        "## Resources of the client",
        "",
        "| Attribute | Page | Description |",
        "|---|---|---|",
    ]
    for stem, resources in modules.items():
        for resource in resources:
            summary = parse_numpydoc(resource.cls.__doc__).summary
            index.append(
                f"| `client.{resource.attribute}` | [{title_from_slug(stem)}]({stem}.md)"
                f" | {cell(escape_text(summary))} |"
            )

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
    for name, kind, func in _members(client_cls):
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
        base = next(b for b in cls.__mro__[1:] if b in public or b.__module__ == "builtins")
        base_name = f"{pkg}.{public[base]}" if base in public else base.__name__
        doc = parse_numpydoc(cls.__doc__)
        error_page += [f"## `{pkg}.{name}`", "", f"Subclass of `{base_name}`.", "", *_doc_text(doc)]
        if "__init__" in vars(cls):
            error_page += _constructor(f"{pkg}.{name}", cls, doc)

    pages: dict[str, str] = {}
    _add_page(pages, f"{SDK_DIR}/index.md", render_page(index, source))
    _add_page(pages, f"{SDK_DIR}/client.md", render_page(client, source))
    _add_page(pages, f"{SDK_DIR}/errors.md", render_page(error_page, source))
    for stem, funcs in functions.items():
        lines = [
            f"# Python SDK: {title_from_slug(stem)}",
            "",
            "Part of the [Python SDK reference](index.md).",
            "",
        ]
        for name, func in funcs:
            lines += _render_member(f"{pkg}.{name}", _STATIC, func, package, 2)
        _add_page(pages, f"{SDK_DIR}/{stem}.md", render_page(lines, source))
    for stem, resources in modules.items():
        lines = [
            f"# Python SDK: {title_from_slug(stem)}",
            "",
            "Part of the [Python SDK reference](index.md).",
            "",
        ]
        for resource in resources:
            lines += [f"## `client.{resource.attribute}`", ""]
            if resource.note:
                lines += [escape_text(paragraphs(resource.note)), ""]
            lines += _doc_text(parse_numpydoc(resource.cls.__doc__))
            for name, kind, func in _members(resource.cls):
                lines += _render_member(
                    f"client.{resource.attribute}.{name}", kind, func, package, 3
                )
        _add_page(pages, f"{SDK_DIR}/{stem}.md", render_page(lines, source))
    return pages
