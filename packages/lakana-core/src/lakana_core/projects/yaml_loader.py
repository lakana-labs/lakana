"""YAML loading for repository content: SafeLoader semantics, no anchors, no aliases.

Refusing anchors and aliases makes alias expansion ("billion laughs")
impossible, so the byte limit checked before parsing bounds memory. Duplicate
keys and ``<<`` merge keys are refused too: PyYAML would otherwise keep the
last of two equal keys and splice merged keys in silently, so what a reviewer
reads would not be what the platform applies.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum

import yaml
import yaml.constructor
import yaml.reader
from yaml.events import AliasEvent, CollectionStartEvent, ScalarEvent
from yaml.nodes import MappingNode, Node, SequenceNode

from lakana_core.errors import ValidationError


class PathStep(Enum):
    """A `YamlError.path` step that is no key's name."""

    IN_A_KEY = "in a key"
    """A step into a key that is itself a mapping or a list (``? {a: 1}``). Such a key has no
    name to stand for, and the names inside it may be anything, a model's among them."""

    ITS_VALUE = "its value"
    """The last step to a value refused as it was built (``!!int gold.m``). The message may quote
    the value's text, so it may name anything, a model among them."""

    BUILT_KEY = "a key that is not text"
    """A scalar key whose tag is not ``!!str`` (``!!binary Z29sZC5i``, ``1``). A refusal quotes
    the key as built, which its written text does not show: ``b'gold.b'``."""


IN_A_KEY = PathStep.IN_A_KEY
ITS_VALUE = PathStep.ITS_VALUE
BUILT_KEY = PathStep.BUILT_KEY

_WORD = re.compile(r"[A-Za-z0-9_-]*")
_MERGE_KEY = "<<"


def may_quote_a_name(path: Sequence[object]) -> bool:
    """Say whether a refusal at `path` may quote a table's or model's dotted name.

    Parameters
    ----------
    path
        A `YamlError.path`, or the part of one below a place whose own name may be quoted.

    Returns
    -------
    bool
        True when a step is a `PathStep` (its text may be anything), or a key that is not one
        word of ASCII letters, digits, ``_`` and ``-``: a dotted name always holds a dot, and a
        field or pointer name never does. The merge key ``<<``, whose refusal quotes no name, is
        no such key.
    """
    return any(
        isinstance(step, PathStep)
        or (isinstance(step, str) and step != _MERGE_KEY and not _WORD.fullmatch(step))
        for step in path
    )


class YamlError(ValidationError):
    """A YAML document that is malformed, too large or uses anchors/aliases.

    Parameters
    ----------
    message
        What is wrong.
    line
        1-based line within the document, if known.
    path
        The keys (and list positions) down to a repeated or merge key, the key last; empty for
        any other problem. A caller whose message must not be shown to everyone can tell by it
        what the key's name says of. A key that is itself a mapping or a list stands in it as
        `IN_A_KEY`, the keys inside it following. A value refused as it was built (a tag that
        is unknown or does not fit it) is reached the same way, `ITS_VALUE` last.
    """

    def __init__(
        self, message: str, line: int | None = None, path: tuple[object, ...] = ()
    ) -> None:
        self.line = line
        self.path = path
        super().__init__(message)


class YamlTooManyEntries(YamlError):
    """A document with more keys and list items than its caller accepts, refused while parsing.

    Parameters
    ----------
    message
        What is wrong.
    line
        1-based line of the first entry past the limit.
    """


_MAX_DEPTH = 64
"""Deepest nesting accepted; stops recursion far below Python's limit."""

_MAX_KEY_CHARS = 80
"""The most characters of a key a message repeats; a longer key is cut and ends in ``…``."""


def shown_key(key: object) -> str:
    """Render a key or value from a document for a message: one line, at most 80 characters.

    Parameters
    ----------
    key
        A key, an index or a value from the document.

    Returns
    -------
    str
        Its text with each non-printable character ASCII-escaped, so that it cannot start a
        second line while the other letters stay readable, and cut to `_MAX_KEY_CHARS` with a
        trailing ``…``, never inside an escape.
    """
    # jscpd:ignore-start
    # The SDK may not import core, so this cut is copied in lakana/assets.py `_loc`; the cases of
    # test_a_bad_text_gets_the_same_words_from_deploy_and_the_sdk
    # (packages/lakana-worker/tests/test_discovery_harness_parity.py) pin the two.
    pieces: list[str] = []
    length = 0
    for char in str(key):
        piece = char if char.isprintable() else ascii(char)[1:-1]
        pieces.append(piece)
        length += len(piece)
        if length > _MAX_KEY_CHARS:  # cut: drop whole pieces until the ellipsis fits
            while length > _MAX_KEY_CHARS - 1:
                length -= len(pieces.pop())
            return "".join(pieces) + "…"
    return "".join(pieces)
    # jscpd:ignore-end


class _AliasRefused(yaml.MarkedYAMLError):
    """Raised by `_NoAliasLoader` at the first anchor or alias."""


class _TooDeep(yaml.MarkedYAMLError):
    """Raised by `_NoAliasLoader` when nesting exceeds `_MAX_DEPTH`."""


class _AmbiguousMapping(yaml.MarkedYAMLError):
    """Raised by `_NoAliasLoader` at a duplicate key or a merge key, `key` the refused key."""

    key: Node | None = None


class _TooMany(yaml.MarkedYAMLError):
    """Raised by `_NoAliasLoader` at the first key or list item past `max_entries`."""


_MERGE_TAG = "tag:yaml.org,2002:merge"


class _NoAliasLoader(yaml.SafeLoader):
    """A `SafeLoader` that refuses anchors, aliases, merge keys, duplicate keys and deep nesting.

    With `max_entries` set it also counts every mapping key and list item as it composes them and
    stops at the first one past the limit, before any Python value is built.
    """

    _depth = 0
    _entries = 0
    max_entries: int | None = None
    failed_at: Node | None = None
    """The innermost node whose building failed, for the refusal's path."""

    def construct_object(self, node: Node, deep: bool = False) -> object:
        """Build one node's value, noting the node if it fails.

        Parameters
        ----------
        node
            The node.
        deep
            As PyYAML passes it.

        Returns
        -------
        object
            The value.
        """
        try:
            return super().construct_object(node, deep=deep)
        except Exception:
            self.failed_at = self.failed_at or node
            raise

    def construct_mapping(self, node: MappingNode, deep: bool = False) -> dict[object, object]:
        """Refuse a merge key or a repeated key, then build the mapping.

        Parameters
        ----------
        node
            The mapping node.
        deep
            As PyYAML passes it.

        Returns
        -------
        dict
            The constructed mapping.

        Raises
        ------
        _AmbiguousMapping
            At the first merge key or the second occurrence of a key.
        """
        seen: set[object] = set()
        for key_node, _ in node.value:
            if key_node.tag == _MERGE_TAG:
                refused = _AmbiguousMapping(
                    problem="merge keys (<<) are not allowed", problem_mark=key_node.start_mark
                )
                refused.key = key_node
                raise refused
            try:
                key = self.construct_object(key_node, deep=True)
                if key in seen:
                    shown = f"'{shown_key(key)}'" if isinstance(key, str) else shown_key(repr(key))
                    refused = _AmbiguousMapping(
                        problem=f"duplicate key {shown}",
                        problem_mark=key_node.start_mark,
                    )
                    refused.key = key_node
                    raise refused
                seen.add(key)
            except TypeError:  # unhashable key: PyYAML's own refusal below names it
                break
        return super().construct_mapping(node, deep=deep)

    def compose_node(self, parent: Node | None, index: object) -> Node | None:
        """Compose one node, refusing it if it carries an anchor or is an alias.

        Parameters
        ----------
        parent
            The parent node, as PyYAML passes it.
        index
            The key or position within the parent, as PyYAML passes it.

        Returns
        -------
        yaml.nodes.Node or None
            The composed node.

        Raises
        ------
        _AliasRefused
            At the first anchor or alias.
        _TooDeep
            When nesting exceeds `_MAX_DEPTH`.
        _TooMany
            At the first key or list item past `max_entries`.
        """
        event = self.peek_event()
        anchored = isinstance(event, ScalarEvent | CollectionStartEvent) and event.anchor
        if isinstance(event, AliasEvent) or anchored:
            raise _AliasRefused(
                problem="anchors and aliases are not allowed", problem_mark=event.start_mark
            )
        if self._depth >= _MAX_DEPTH:
            raise _TooDeep(problem="nesting is too deep", problem_mark=event.start_mark)
        # A key is composed with index None and a list item with its position; a value gets its
        # key's node, so it is not counted twice. The count equals keys plus list items.
        if self.max_entries is not None and parent is not None and not isinstance(index, Node):
            self._entries += 1
            if self._entries > self.max_entries:
                raise _TooMany(problem="too many entries", problem_mark=event.start_mark)
        self._depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1


_BOOL_TAG = "tag:yaml.org,2002:bool"


class _Yaml12Loader(_NoAliasLoader):
    """A `_NoAliasLoader` that reads only ``true`` and ``false`` as booleans, as YAML 1.2 does.

    PyYAML follows YAML 1.1, where ``on``, ``off``, ``yes`` and ``no`` are booleans too: a key
    ``on:`` would load as ``True`` and a name such as ``no`` as a boolean. Files whose keys and
    names are plain words read them as the text they show.
    """


_Yaml12Loader.yaml_implicit_resolvers = {
    first: [(tag, pattern) for tag, pattern in resolvers if tag != _BOOL_TAG]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Yaml12Loader.add_implicit_resolver(
    _BOOL_TAG, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


def _reader_line(text: str, exc: yaml.reader.ReaderError) -> int | None:
    """Find the line of the character PyYAML's reader refused.

    Parameters
    ----------
    text
        The document.
    exc
        The reader's error.

    Returns
    -------
    int or None
        The 1-based line, or `None` when the error has no position.
    """
    position = getattr(exc, "position", None)
    return text.count("\n", 0, position) + 1 if isinstance(position, int) else None


def _load(
    text: str,
    *,
    what: str,
    max_bytes: int,
    max_entries: int | None = None,
    yaml12_booleans: bool = False,
) -> tuple[object, Node | None]:
    """Parse one YAML document from untrusted repository content, keeping its node tree.

    Parameters
    ----------
    text
        The document.
    what
        Names the document in error messages, e.g. ``"lakana.yaml"``.
    max_bytes
        Largest accepted UTF-8 size.
    max_entries
        The most keys and list items accepted, counted while composing; `None` for no limit.
    yaml12_booleans
        Read only ``true`` and ``false`` (any case of the first letter, or all capitals) as
        booleans, so ``on``, ``off``, ``yes`` and ``no`` stay text.

    Returns
    -------
    tuple of (object, Node or None)
        The loaded value (`None` for an empty document) and the composed node it was built from.

    Raises
    ------
    YamlError
        As `load_yaml` documents.
    YamlTooManyEntries
        At the first key or list item past `max_entries`.
    """
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        # Half of a surrogate pair: a Python string can hold one, a UTF-8 file cannot.
        raise YamlError(
            f"{what} is not valid YAML: it holds the character U+{ord(text[exc.start]):04X}, which "
            "YAML does not allow; remove it",
            text.count("\n", 0, exc.start) + 1,
        ) from exc
    if size > max_bytes:
        raise YamlError(f"{what} is larger than {max_bytes // 1024} KiB.")
    try:
        # Built inside the try: the reader refuses a control character in its constructor.
        loader_class = _Yaml12Loader if yaml12_booleans else _NoAliasLoader
        loader = loader_class(text)  # nosec B506 -- a SafeLoader subclass
    except yaml.reader.ReaderError as exc:
        raise YamlError(
            f"{what} is not valid YAML: it holds the character U+{exc.character:04X}, which "
            "YAML does not allow; remove it",
            _reader_line(text, exc),
        ) from exc
    loader.max_entries = max_entries
    node: Node | None = None
    try:
        node = loader.get_single_node()
        return (None if node is None else loader.construct_document(node)), node
    except _AliasRefused as exc:
        line = exc.problem_mark.line + 1 if exc.problem_mark is not None else None
        raise YamlError(f"{what}: anchors and aliases are not allowed.", line) from exc
    except _AmbiguousMapping as exc:
        line = exc.problem_mark.line + 1 if exc.problem_mark is not None else None
        raise YamlError(f"{what}: {exc.problem}.", line, _path_to(node, exc.key)) from exc
    except _TooDeep as exc:
        line = exc.problem_mark.line + 1 if exc.problem_mark is not None else None
        raise YamlError(f"{what}: nesting is deeper than {_MAX_DEPTH} levels.", line) from exc
    except _TooMany as exc:
        line = exc.problem_mark.line + 1 if exc.problem_mark is not None else None
        raise YamlTooManyEntries(
            f"{what} has more than {max_entries} keys and list items.", line
        ) from exc
    except yaml.MarkedYAMLError as exc:
        line = exc.problem_mark.line + 1 if exc.problem_mark is not None else None
        path = _value_path(node, loader.failed_at)
        raise YamlError(f"{what} is not valid YAML: {exc.problem}", line, path) from exc
    except (ValueError, TypeError, OverflowError) as exc:
        path = _value_path(node, loader.failed_at)
        raise YamlError(f"{what} has an invalid value: {exc}", None, path) from exc
    except yaml.YAMLError as exc:  # pragma: no cover -- every PyYAML parse error is marked
        raise YamlError(f"{what} is not valid YAML.") from exc
    finally:
        loader.dispose()


def _value_path(root: Node | None, failed: Node | None) -> tuple[object, ...]:
    """Find the path of a value refused as it was built, `ITS_VALUE` last.

    Parameters
    ----------
    root
        The document's node; `None` when it was not composed.
    failed
        The node whose building failed (`_NoAliasLoader.failed_at`); `None` when the refusal
        came before any was built.

    Returns
    -------
    tuple
        `_path_to` the node, then `ITS_VALUE`; empty when no node failed.
    """
    return () if failed is None else (*_path_to(root, failed), ITS_VALUE)


def _path_to(root: Node | None, target: Node | None) -> tuple[object, ...]:
    """Find the keys down to one node of a composed document.

    Parameters
    ----------
    root
        The document's node; `None` when it was not composed.
    target
        A node in it, a key or a value, compared by identity.

    Returns
    -------
    tuple
        The keys' values (and list positions) down to `target`, a key's own value last; a key
        that is itself a mapping or a list stands as `IN_A_KEY`, and so does the way to its
        value. Empty for the document's own node and for no target.
    """
    paths: dict[int, tuple[object, ...]] = {}
    stack: list[tuple[tuple[object, ...], Node | None]] = [((), root)]
    while stack:
        path, node = stack.pop()
        paths[id(node)] = path
        if isinstance(node, MappingNode):
            for key_node, value_node in node.value:
                if isinstance(key_node, MappingNode | SequenceNode):
                    stack.append(((*path, IN_A_KEY), key_node))
                    stack.append(((*path, IN_A_KEY), value_node))
                else:
                    text = key_node.tag in (_STR_TAG, _MERGE_TAG)
                    step = key_node.value if text else BUILT_KEY
                    paths[id(key_node)] = (*path, step)
                    stack.append(((*path, step), value_node))
        elif isinstance(node, SequenceNode):
            stack.extend(((*path, index), item) for index, item in enumerate(node.value))
    return paths.get(id(target), ())


@dataclass(frozen=True)
class KeyLines:
    """The line of every key of one document, from the parse that loaded it.

    `key_line` composes the document again on each call; a caller with many issues for one
    document uses this instead, so reporting them costs one parse, not one per issue.

    Parameters
    ----------
    lines
        Path of keys from the top → the 1-based line of its last key. A key inside a list is
        reached through the item's index.
    top
        Each top-level key as written in the document, with its line, in document order; the
        loaded mapping has its keys in the same order.
    """

    lines: Mapping[tuple[object, ...], int] = field(default_factory=dict)
    top: tuple[tuple[str, int], ...] = ()

    def line(self, path: Sequence[object]) -> int | None:
        """Find a key's line as `key_line` does: the deepest key of `path` that exists.

        Parameters
        ----------
        path
            The keys from the top.

        Returns
        -------
        int or None
            The 1-based line; `None` if not even the first key exists.
        """
        for end in range(len(path), 0, -1):
            found = self.lines.get(tuple(path[:end]))
            if found is not None:
                return found
        return None


_STR_TAG = "tag:yaml.org,2002:str"


def _key_value(node: Node) -> object:
    """Read a key the way the load read it, so a path from the loaded value finds its line.

    Parameters
    ----------
    node
        A key's scalar node.

    Returns
    -------
    object
        The key as loaded: ``1`` for ``1:``, `None` for ``null:``; its text when it is a string.
    """
    if node.tag == _STR_TAG:
        return node.value
    return yaml.constructor.SafeConstructor().construct_object(node)  # nosec B506


def _key_lines(root: Node | None) -> KeyLines:
    """Index the line of every key of a composed document.

    Parameters
    ----------
    root
        The document's node, or `None` for an empty one.

    Returns
    -------
    KeyLines
        Every key path and its line; a key's first occurrence wins. A key that loads as
        something other than a string (``1:``, ``null:``) is found by its loaded value too, and
        the keys below it only by that value, as a validation error's location names them.
    """
    lines: dict[tuple[object, ...], int] = {}
    top = tuple(
        (str(key_node.value), key_node.start_mark.line + 1)
        for key_node, _ in (root.value if isinstance(root, MappingNode) else ())
    )
    stack: list[tuple[tuple[object, ...], Node | None]] = [((), root)]
    while stack:
        path, node = stack.pop()
        if isinstance(node, MappingNode):
            # Every key is a scalar here: the load refused a list or mapping key as unhashable.
            for key_node, value_node in node.value:
                line = key_node.start_mark.line + 1
                lines.setdefault((*path, key_node.value), line)
                here = (*path, _key_value(key_node))
                lines.setdefault(here, line)
                stack.append((here, value_node))
        elif isinstance(node, SequenceNode):
            stack.extend(((*path, index), item) for index, item in enumerate(node.value))
    return KeyLines(lines, top)


def load_yaml_with_lines(
    text: str,
    *,
    what: str,
    max_bytes: int,
    max_entries: int | None = None,
    yaml12_booleans: bool = False,
) -> tuple[object, KeyLines]:
    """Parse one YAML document once, returning its value and the line of every key.

    Parameters
    ----------
    text
        The document.
    what
        Names the document in error messages.
    max_bytes
        Largest accepted UTF-8 size.
    max_entries
        The most keys and list items accepted, counted while composing; `None` for no limit.
    yaml12_booleans
        As `_load`: only ``true`` and ``false`` are booleans.

    Returns
    -------
    tuple of (object, KeyLines)
        The loaded value (`None` for an empty document) and its keys' lines.

    Raises
    ------
    YamlError
        As `load_yaml` documents.
    YamlTooManyEntries
        At the first key or list item past `max_entries`, before any value is built.
    """
    value, node = _load(
        text,
        what=what,
        max_bytes=max_bytes,
        max_entries=max_entries,
        yaml12_booleans=yaml12_booleans,
    )
    return value, _key_lines(node)


def load_yaml(text: str, *, what: str, max_bytes: int) -> object:
    """Parse one YAML document from untrusted repository content.

    Parameters
    ----------
    text
        The document.
    what
        Names the document in error messages, e.g. ``"lakana.yaml"``.
    max_bytes
        Largest accepted UTF-8 size.

    Returns
    -------
    object
        The loaded value; `None` for an empty document.

    Raises
    ------
    YamlError
        If the document is too large, malformed, nested too deeply, has a
        value PyYAML cannot construct, uses an anchor, alias or merge key, or
        repeats a key.
    """
    return _load(text, what=what, max_bytes=max_bytes)[0]


def _find_key(node: Node | None, name: object) -> tuple[Node, Node] | None:
    """Find a key in a mapping node.

    Parameters
    ----------
    node
        Any node of a composed document, or `None` for an empty one.
    name
        The key to look for.

    Returns
    -------
    tuple of Node or None
        The key node and its value node; `None` if `node` is not a mapping or has no such key.
    """
    if not isinstance(node, MappingNode):
        return None
    for key_node, value_node in node.value:
        if getattr(key_node, "value", None) == name:
            return key_node, value_node
    return None


def key_line(text: str, path: Sequence[object]) -> int | None:
    """Find the line of a key inside a document, to point an issue at it.

    Parameters
    ----------
    text
        The document, already accepted by `load_yaml`.
    path
        The keys from the top: ``("jobs", "daily", "schedule", "cron")``. A part that is not a
        key of the mapping at that point ends the walk.

    Returns
    -------
    int or None
        The 1-based line of the last key reached; `None` if not even the first key exists or the
        document cannot be read.
    """
    try:
        node = yaml.compose(text, Loader=_NoAliasLoader)
    except yaml.YAMLError:
        return None
    line: int | None = None
    for part in path:
        found = _find_key(node, part)
        if found is None:
            break
        key_node, node = found
        line = key_node.start_mark.line + 1
    return line


def matching_key_lines(text: str, path: Sequence[str]) -> list[tuple[tuple[str, ...], int]]:
    """Find every key a path names inside a document, with its line.

    Parameters
    ----------
    text
        The document.
    path
        The keys from the top, each a whole key (a key may hold dots, as a table name does):
        ``("defaults", "layer")``. A part ``*`` matches any one key at its level.

    Returns
    -------
    list of tuple
        Each match's keys from the top, the ``*`` parts replaced by the keys they matched, and
        the 1-based line of its last key, in the order of the document; empty when nothing
        matches or the document cannot be read.
    """
    try:
        root = yaml.compose(text, Loader=_NoAliasLoader)
    except yaml.YAMLError:
        return []
    found: list[tuple[tuple[str, ...], int]] = []

    def walk(node: Node | None, rest: Sequence[str], keys: tuple[str, ...]) -> None:
        """Follow the rest of the path from a node.

        Parameters
        ----------
        node
            The node reached so far.
        rest
            The parts of the path still to follow.
        keys
            The keys followed so far.
        """
        if not isinstance(node, MappingNode):
            return
        for key_node, value_node in node.value:
            key = getattr(key_node, "value", None)
            if not isinstance(key, str) or rest[0] not in ("*", key):
                continue
            if len(rest) == 1:
                found.append(((*keys, key), key_node.start_mark.line + 1))
            else:
                walk(value_node, rest[1:], (*keys, key))

    if path:
        walk(root, path, ())
    return found
