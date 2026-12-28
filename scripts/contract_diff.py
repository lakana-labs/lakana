"""Classify the differences between two contract snapshots as breaking, additive or to review.

The Python SDK, the command line, the settings, the project files and the tools for AI agents are
promised like the REST API (``docs/site/reference/stability.md``). Each has a snapshot in
``docs/contract/``, generated from the code by ``scripts/generate_reference.py``
(``scripts/reference/contract.py``); CI's ``conventional`` check compares the pull request's copy
of each with the base branch's and, with ``--require-breaking-title``, fails when a breaking
difference is not announced by a ``!`` in the pull request title, as ``scripts/openapi_diff.py``
does for ``openapi.json``.

A difference is **breaking** when a call, a command, a setting or a project file that worked
may stop working or do something else:

- a name removed: a method, function, class, field, command, setting, key of a project file;
- a parameter, argument, option or one of its spellings removed; a parameter that can no
  longer be passed by position or by keyword; a positional parameter or argument moved; an
  option that turns from a flag into one that takes a value or back; an option or argument
  that can no longer be repeated;
- a parameter, option, setting or key that becomes required, or a new one that is required
  (a new key of a project file only when the place above it existed);
- a changed default, except an object default that only gains keys (every earlier key keeps
  its value), which is additive; values are compared as JSON, so ``1``, ``true`` and ``1.0``
  differ, at any depth;
- a narrower value: an allowed value removed, a list of allowed values where any value was
  allowed, a JSON type removed, a new or tighter bound or pattern, a setting of another type;
- a setting no longer read by a component, or under an old name it was read by;
- an exit code that no longer means an error it meant;
- a changed value of a constant (``lakana.ingest.files.SOURCE_MODIFIED``);
- a field of a tool's answer that is removed, or that may now hold another JSON type (``null``
  among them), since an agent's program reads it; a tool that no longer only reads;
- a changed kind (a method that became a property) or base class of an error, or an alias
  (``lakana.ml.log_metrics``) that names another export.

Everything else that changes a snapshot is **additive**: a new name, an optional parameter or
option, a new spelling or allowed value, a wider type or bound, an option that can now be
repeated, a new field of a tool's answer, a JSON type such a field no longer takes, a tool that
now only reads, a deprecation, and a setting renamed the documented way (the old item gone, its name
among the new item's ``old_names``, so it is still read). Positions of the
fields of a data class are not compared (they are built by keyword), and neither is anything a
snapshot holds that this script does not know, such as whether help hides a command: text is
neither breaking nor additive. A setting's type is compared as its text, so any change of it
counts as breaking.

A changed type annotation of the SDK (a parameter's or a field's ``annotation``, a call's
``returns``) **needs review**: ``X`` → ``X | None`` widens a parameter but may narrow an answer,
and a text cannot tell which, so it is neither breaking nor additive. It is listed in its own
group with a ``::notice::`` and never fails the check or asks for ``!``; the reviewer judges it
by the stability page. An annotation the head no longer holds is listed as removed; one only the
head holds is not compared (a base from before the snapshot held types has none). Not compared
because no snapshot holds it: the type of a CLI option's value.

Usage: ``python3 scripts/contract_diff.py BASE HEAD [--require-breaking-title]``; the title is
read from ``PR_TITLE``. A missing BASE (a branch that predates the snapshot) is not an error.
The script uses only the standard library, so CI runs it without installing the project.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BREAKING_TITLE = re.compile(r"^[a-z]+(?:\([^)]*\))?!:")
"""A title marked breaking; the same rule as ``check_conventional.py``'s."""

CONTRACT_URL = "https://lakana-labs.github.io/lakana/reference/stability/"
REGENERATE = "uv run python scripts/generate_reference.py"
SURFACE_NAMES = {
    "sdk": "Python SDK",
    "cli": "command line",
    "settings": "settings",
    "project-files": "project files",
    "mcp": "tools for AI agents",
}
"""Each surface as the stability page names it."""

_POSITIONAL = {"positional only", "positional or keyword", "positional"}
_KEYWORD = {"positional or keyword", "keyword only"}
_UPPER = {"maximum", "exclusiveMaximum", "maxLength", "maxItems", "lt", "le"}
"""Bounds that allow more when they grow; the others allow more when they shrink."""

Item = Mapping[str, Any]


@dataclass(frozen=True)
class Change:
    """One difference between two snapshots.

    Parameters
    ----------
    breaking
        Whether something that worked may stop working.
    where
        The item, and the place in it: ``lakana.Client.tables.get: parameter `name```.
    what
        What changed, for example ``removed``.
    review
        Whether a person decides: a changed type annotation of the SDK may widen what a call
        takes or narrow what it gets, so it is neither breaking nor additive by itself.
    """

    breaking: bool
    where: str
    what: str
    review: bool = False

    def __str__(self) -> str:
        return f"{self.where}: {self.what}"


def _shown(value: object) -> str:
    """Write a value in a message.

    Parameters
    ----------
    value
        A value from a snapshot.

    Returns
    -------
    str
        A string as it is; anything else as JSON.
    """
    return value if isinstance(value, str) else json.dumps(value)


def _same(base: object, head: object) -> bool:
    """Compare two JSON values, their types included.

    Parameters
    ----------
    base
        A value from a snapshot.
    head
        Another.

    Returns
    -------
    bool
        Whether they are the same JSON value: Python's ``1 == True == 1.0`` is not, here, at any
        depth of a list or an object.
    """
    if type(base) is not type(head):
        return False
    if isinstance(base, dict) and isinstance(head, dict):
        return base.keys() == head.keys() and all(_same(base[k], head[k]) for k in base)
    if isinstance(base, list) and isinstance(head, list):
        return len(base) == len(head) and all(map(_same, base, head))
    return base == head


def _gained_keys(base: object, head: object, prefix: str = "") -> list[str] | None:
    """Name the keys an object default gained, when gaining keys is all that changed.

    Parameters
    ----------
    base
        The earlier default.
    head
        The later default.
    prefix
        The dotted path of the objects above, for nested keys.

    Returns
    -------
    list[str] or None
        The dotted names of the new keys, when both defaults are objects and every key of the
        earlier one is still there with the same value (or, for an object, one that only gained
        keys itself); ``None`` for any other change, which counts as breaking.
    """
    if not isinstance(base, dict) or not isinstance(head, dict):
        return None
    gained: list[str] = []
    for key, value in base.items():
        if key not in head:
            return None
        if _same(head[key], value):
            continue
        inner = _gained_keys(value, head[key], f"{prefix}{key}.")
        if not inner:
            return None
        gained.extend(inner)
    gained.extend(f"{prefix}{key}" for key in head if key not in base)
    return gained or None


class _Diff:
    """Collects the changes of one comparison."""

    def __init__(self) -> None:
        self.changes: list[Change] = []

    def add(self, breaking: bool, where: str, what: str) -> None:
        """Record a change.

        Parameters
        ----------
        breaking
            Whether it is breaking.
        where
            Where it is.
        what
            What changed.
        """
        self.changes.append(Change(breaking, where, what))

    def annotation(self, where: str, label: str, base: object, head: object) -> None:
        """Record a changed or removed type annotation for review.

        Parameters
        ----------
        where
            Where it is.
        label
            ``type`` for a parameter or a field, ``returns`` for what a call gives.
        base
            The earlier annotation as text; ``None`` when the snapshot holds none.
        head
            The later annotation.
        """
        if base is None or base == head:
            return  # a base from before #1044 holds no annotation: one only the head has is new
        what = f"{label} `{base}` removed" if head is None else f"{label} `{base}` is now `{head}`"
        self.changes.append(Change(False, where, what, True))

    def listed(self, where: str, label: str, base: Sequence[Any], head: Sequence[Any]) -> None:
        """Compare two lists whose removed members break and whose new members are additive.

        Parameters
        ----------
        where
            Where the lists are.
        label
            What a member is, for example ``value`` or ``reader``.
        base
            The earlier list.
        head
            The later list.
        """
        for value in base:
            if not any(_same(value, other) for other in head):
                self.add(True, where, f"{label} `{_shown(value)}` removed")
        for value in head:
            if not any(_same(value, other) for other in base):
                self.add(False, where, f"{label} `{_shown(value)}` added")

    def values(self, where: str, base: Item, head: Item) -> None:
        """Compare what a place accepts: its required flag, default, type, values and bounds.

        Parameters
        ----------
        where
            Where the place is.
        base
            The earlier place (an item, a parameter or an option).
        head
            The later place.
        """
        was, now = bool(base.get("required")), bool(head.get("required"))
        if now and not was:
            self.add(True, where, "now required")
        elif was and not now:
            self.add(False, where, "now optional")
        if not now and not was and not _same(base.get("default"), head.get("default")):
            old, new = base.get("default"), head.get("default")
            gained = _gained_keys(old, new)
            if gained:
                self.add(False, where, f"default gains {', '.join(f'`{k}`' for k in gained)}")
            else:
                self.add(True, where, f"default {_shown(old)} is now {_shown(new)}")
        if bool(base.get("flag")) != bool(head.get("flag")):
            self.add(True, where, "now a flag" if head.get("flag") else "now takes a value")
        if base.get("repeatable") and not head.get("repeatable"):
            self.add(True, where, "no longer repeatable")
        elif head.get("repeatable") and not base.get("repeatable"):
            self.add(False, where, "now repeatable")
        self.types(where, base.get("type"), head.get("type"))
        self.annotation(where, "type", base.get("annotation"), head.get("annotation"))
        self.allowed(where, base.get("values"), head.get("values"))
        self.bounds(where, base.get("bounds") or {}, head.get("bounds") or {})
        self.pattern(where, base.get("pattern"), head.get("pattern"))

    def types(self, where: str, base: object, head: object) -> None:
        """Compare the type of a place.

        Parameters
        ----------
        where
            Where the place is.
        base
            The earlier type: a list of JSON types, a setting's type as text, or ``None``.
        head
            The later type.
        """
        if isinstance(base, list) and isinstance(head, list):
            for kind in base:
                if kind not in head:
                    self.add(True, where, f"type `{kind}` removed")
            for kind in head:
                if kind not in base:
                    self.add(False, where, f"type `{kind}` added")
        elif base != head:
            self.add(True, where, f"type {_shown(base)} is now {_shown(head)}")

    def allowed(self, where: str, base: list[Any] | None, head: list[Any] | None) -> None:
        """Compare the allowed values of a place.

        Parameters
        ----------
        where
            Where the place is.
        base
            The earlier values; ``None`` when any value was allowed.
        head
            The later values.
        """
        if base is not None and head is not None:
            self.listed(where, "value", base, head)
        elif head is not None:
            only = ", ".join(f"`{_shown(v)}`" for v in head)
            self.add(True, where, f"now accepts only {only}")
        elif base is not None:
            self.add(False, where, "accepts any value")

    def bounds(self, where: str, base: Mapping[str, Any], head: Mapping[str, Any]) -> None:
        """Compare the bounds of a place.

        Parameters
        ----------
        where
            Where the place is.
        base
            The earlier bounds, by name (``maximum``, ``gt``, ...).
        head
            The later bounds.
        """
        for name in sorted(base):
            if name not in head:
                self.add(False, where, f"bound {name} {base[name]} removed")
            elif head[name] != base[name]:
                wider = (head[name] > base[name]) == (name in _UPPER)
                self.add(not wider, where, f"bound {name} {base[name]} is now {head[name]}")
        for name in sorted(set(head) - set(base)):
            self.add(True, where, f"new bound {name} {head[name]}")

    def pattern(self, where: str, base: str | None, head: str | None) -> None:
        """Compare the pattern of a place.

        Parameters
        ----------
        where
            Where the place is.
        base
            The earlier pattern, or ``None``.
        head
            The later pattern.
        """
        if base is None and head is not None:
            self.add(True, where, f"new pattern {head}")
        elif base is not None and head is None:
            self.add(False, where, f"pattern {base} removed")
        elif base != head:
            self.add(True, where, f"pattern {base} is now {head}")

    def parameters(
        self, where: str, label: str, base: Sequence[Item], head: Sequence[Item], *, ordered: bool
    ) -> None:
        """Compare the parameters of a function, the arguments of a command or fields.

        Parameters
        ----------
        where
            The item.
        label
            What one is: ``parameter``, ``argument`` or ``field``.
        base
            The earlier ones, in order.
        head
            The later ones.
        ordered
            Whether a positional one's place counts; a data class's fields are built by
            keyword, so theirs does not.
        """
        positions = [p["name"] for p in head if p.get("kind") in _POSITIONAL]
        before = [p["name"] for p in base if p.get("kind") in _POSITIONAL]
        found = {p["name"]: p for p in head}
        for param in base:
            name = param["name"]
            place = f"{where}: {label} `{name}`"
            new = found.get(name)
            if new is None:
                self.add(True, place, "removed")
                continue
            kind, now = param.get("kind"), new.get("kind")
            if kind in _POSITIONAL and now not in _POSITIONAL:
                self.add(True, place, "can no longer be passed by position")
            elif ordered and kind in _POSITIONAL and before.index(name) != positions.index(name):
                old, moved = before.index(name) + 1, positions.index(name) + 1
                self.add(True, place, f"moved from position {old} to {moved}")
            if kind in _KEYWORD and now not in _KEYWORD:
                self.add(True, place, "can no longer be passed by keyword")
            self.values(place, param, new)
        known = {p["name"] for p in base}
        for param in head:
            if param["name"] not in known:
                place = f"{where}: {label} `{param['name']}`"
                required = bool(param.get("required"))
                self.add(required, place, "added as required" if required else "added")

    def options(self, where: str, base: Sequence[Item], head: Sequence[Item]) -> None:
        """Compare the options of a command, matched by any spelling they share.

        Parameters
        ----------
        where
            The command.
        base
            The earlier options.
        head
            The later options.
        """
        matched: list[int] = []
        for option in base:
            spellings = option["spellings"]
            place = f"{where}: option `{spellings[0]}`"
            index = next(
                (i for i, o in enumerate(head) if set(o["spellings"]) & set(spellings)), None
            )
            if index is None:
                self.add(True, place, "removed")
                continue
            matched.append(index)
            self.listed(place, "spelling", spellings, head[index]["spellings"])
            self.values(place, option, head[index])
        for index, option in enumerate(head):
            if index not in matched:
                place = f"{where}: option `{option['spellings'][0]}`"
                required = bool(option.get("required"))
                self.add(required, place, "added as required" if required else "added")

    def answer(
        self, where: str, base: Mapping[str, list[str]], head: Mapping[str, list[str]]
    ) -> None:
        """Compare what a tool answers with; the reader is the client, so more types break it.

        Parameters
        ----------
        where
            The tool.
        base
            The JSON types of each field of the earlier answer, by the field's path.
        head
            Those of the later answer.
        """
        for name, before in base.items():
            place = f"{where}: answer `{name}`"
            if name not in head:
                self.add(True, place, "removed")
                continue
            for kind in head[name]:
                if kind not in before:
                    self.add(True, place, f"may now be `{kind}`")
            for kind in before:
                if kind not in head[name]:
                    self.add(False, place, f"is no longer `{kind}`")
        for name in head:
            if name not in base:
                self.add(False, f"{where}: answer `{name}`", "added")

    def item(self, key: str, base: Item, head: Item) -> None:
        """Compare one item that both snapshots have.

        Parameters
        ----------
        key
            The item's key.
        base
            The earlier item.
        head
            The later item.
        """
        for name in ("kind", "base"):
            if base.get(name) != head.get(name):
                self.add(True, key, f"{name} {base.get(name)} is now {head.get(name)}")
        if base.get("kind") == head.get("kind") and base.get("of") != head.get("of"):
            self.add(True, key, f"of {base.get('of')} is now {head.get('of')}")
        if "value" in base and "value" in head and base["value"] != head["value"]:
            self.add(True, key, f"value {base['value']!r} is now {head['value']!r}")
        marker, now = base.get("deprecated"), head.get("deprecated")
        if now is not None and marker is None:
            self.add(
                False,
                key,
                f"deprecated since {now['since']}, removed in {now['removed_in']}; "
                f"use {now['instead']}",
            )
        elif marker is not None and now is None:
            self.add(False, key, "no longer deprecated")
        self.annotation(key, "returns", base.get("returns"), head.get("returns"))
        self.values(key, base, head)
        for name, label in (
            ("readers", "reader"),
            ("old_names", "old name"),
            ("meaning", "meaning"),
        ):
            self.listed(key, label, base.get(name) or [], head.get(name) or [])
        self.parameters(
            key, "parameter", base.get("parameters", []), head.get("parameters", []), ordered=True
        )
        self.parameters(
            key, "argument", base.get("arguments", []), head.get("arguments", []), ordered=True
        )
        self.parameters(key, "field", base.get("fields", []), head.get("fields", []), ordered=False)
        self.options(key, base.get("options", []), head.get("options", []))
        self.answer(key, base.get("answer", {}), head.get("answer", {}))
        if base.get("read_only") and not head.get("read_only"):
            self.add(True, key, "no longer only reads")
        elif head.get("read_only") and not base.get("read_only"):
            self.add(False, key, "now only reads")
        self.metadata_only(key, base, head)
        self.behind_allow(key, base, head)

    def behind_allow(self, key: str, base: Mapping[str, Any], head: Mapping[str, Any]) -> None:
        """Compare which values of ``--allow`` offer a tool to an agent.

        Whoever starts the server relies on both sides: on the tools a value offers, and on it
        offering no other tool there was. A tool that is new is only added.

        Parameters
        ----------
        key
            The tool's name.
        base, head
            The tool in each snapshot. A base from before the option is not compared.
        """
        if "with_allow" not in base or "with_allow" not in head:
            return
        before, after = set(base["with_allow"]), set(head["with_allow"])
        if before and not after:
            self.add(True, key, "now offered without --allow")
        elif after and not before:
            self.add(True, key, f"now needs --allow {' or '.join(sorted(after))}")
        else:
            for value in sorted(before - after):
                self.add(True, key, f"no longer offered with --allow {value}")
            for value in sorted(after - before):
                self.add(True, key, f"now offered with --allow {value}")

    def metadata_only(self, key: str, base: Mapping[str, Any], head: Mapping[str, Any]) -> None:
        """Compare what ``--metadata-only`` keeps from an agent.

        Whoever starts the server with it relies on both sides: on the tools it still offers, and
        on what it holds back.

        Parameters
        ----------
        key
            The tool's name.
        base, head
            The tool in each snapshot. A base from before the option is not compared.
        """
        if "with_metadata_only" not in base or "with_metadata_only" not in head:
            return
        if base["with_metadata_only"] and not head["with_metadata_only"]:
            self.add(True, key, "no longer offered with --metadata-only")
        elif head["with_metadata_only"] and not base["with_metadata_only"]:
            self.add(True, key, "now offered with --metadata-only")
        before = set(base.get("null_with_metadata_only", ()))
        after = set(head.get("null_with_metadata_only", ()))
        for path in sorted(before - after):
            self.add(True, key, f"answer `{path}`: no longer left empty with --metadata-only")
        for path in sorted(after - before):
            self.add(False, key, f"answer `{path}`: now left empty with --metadata-only")


def _parent(key: str) -> str | None:
    """Name the place above a key of a project file.

    Parameters
    ----------
    key
        An item's key, such as ``lakana.yaml:jobs.*.schedule``.

    Returns
    -------
    str or None
        ``lakana.yaml:jobs.*``; ``None`` for a key at the top of its file, or one of another
        surface.
    """
    file, colon, path = key.partition(":")
    if not colon:
        return None
    if path.endswith("[]"):
        return f"{file}:{path.removesuffix('[]')}"
    head, dot, _ = path.rpartition(".")
    return f"{file}:{head}" if dot else None


def compare(base: Mapping[str, Any], head: Mapping[str, Any]) -> list[Change]:
    """Compare two snapshots of one surface.

    Parameters
    ----------
    base
        The earlier snapshot (the base branch's).
    head
        The later snapshot (the pull request's).

    Returns
    -------
    list of Change
        Every difference: the removed items, the added ones, then those of each item both have,
        by key.

    Raises
    ------
    ValueError
        When the two are snapshots of different surfaces.
    """
    if base["surface"] != head["surface"]:
        raise ValueError(
            f"The diff compares the {base['surface']} snapshot with the {head['surface']} one; "
            "give it two snapshots of the same surface."
        )
    old, new = base["items"], head["items"]
    renamed = {name: key for key, item in new.items() for name in item.get("old_names") or []}
    diff = _Diff()
    for key in sorted(old):
        if key in new:
            continue
        if key in renamed:
            diff.add(False, key, f"renamed to `{renamed[key]}`; the old name is still read")
        else:
            diff.add(True, key, "removed")
    for key in sorted(new):
        if key in old:
            continue
        parent = _parent(key)
        required = bool(new[key].get("required")) and (parent is None or parent in old)
        diff.add(required, key, "added as required" if required else "added")
    for key in sorted(old):
        if key in new:
            diff.item(key, old[key], new[key])
    return diff.changes


def _load(path: str) -> Mapping[str, Any]:
    """Read a snapshot.

    Parameters
    ----------
    path
        Its file.

    Returns
    -------
    Mapping
        The snapshot.

    Raises
    ------
    ValueError
        When the file is not JSON, or not ``{"surface": ..., "items": {...}}``.
    """
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(
            f"{path} is not a contract snapshot ({error}); regenerate it with `{REGENERATE}`."
        ) from error
    if not (
        isinstance(doc, dict)
        and isinstance(doc.get("surface"), str)
        and isinstance(doc.get("items"), dict)
    ):
        raise ValueError(
            f'{path} is not a contract snapshot: it needs "surface" and "items"; regenerate it '
            f"with `{REGENERATE}`."
        )
    return doc


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """Compare two snapshots and, if asked, require a breaking title.

    Parameters
    ----------
    argv
        Command-line arguments; ``None`` reads ``sys.argv``.
    environ
        Where to read ``PR_TITLE``; defaults to ``os.environ``.

    Returns
    -------
    int
        1 when a snapshot cannot be read, or when ``--require-breaking-title`` is given and a
        breaking change meets a title without ``!``; 0 otherwise.
    """
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("base", help="the earlier snapshot (the base branch's)")
    parser.add_argument("head", help="the later snapshot (the pull request's)")
    parser.add_argument(
        "--require-breaking-title",
        action="store_true",
        help="fail when a breaking change meets a PR_TITLE without '!'",
    )
    args = parser.parse_args(argv)
    env = environ if environ is not None else os.environ
    if not Path(args.base).exists():
        print(f"{args.base} has no snapshot: nothing to compare it with.")
        return 0
    if not Path(args.head).exists():
        print(
            f"::error::{args.head}: no such file. Generate it with `{REGENERATE}` and commit it.",
            file=sys.stderr,
        )
        return 1
    try:
        head = _load(args.head)
        changes = compare(_load(args.base), head)
    except ValueError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    name = SURFACE_NAMES.get(head["surface"], head["surface"])
    if not changes:
        print(f"The {name} did not change.")
        return 0
    breaking = [str(change) for change in changes if change.breaking]
    additive = [str(change) for change in changes if not change.breaking and not change.review]
    review = [str(change) for change in changes if change.review]
    for title, items in (
        (f"Breaking changes of the {name}", breaking),
        (f"Additive changes of the {name}", additive),
        (f"Changes of the {name} that need review", review),
    ):
        if items:
            print(f"{title} ({len(items)}):")
            print("\n".join(f"  - {item}" for item in items))
    if review:
        print(
            f"::notice::{len(review)} change(s) to the {name} need review: a changed type is "
            "neither breaking nor additive by itself. Check each against the stability page "
            f"(a narrower parameter or a wider answer breaks a caller): {CONTRACT_URL}"
        )
    if not breaking:
        if review:
            print(
                "Nothing breaking by the rules the check knows; the snapshot is all this needs "
                "once a reviewer has judged the type change(s) above against the stability page."
            )
        else:
            print("No breaking change: the updated snapshot is all this needs.")
        return 0
    if args.require_breaking_title and not BREAKING_TITLE.match(env.get("PR_TITLE", "")):
        print(
            f"::error::This pull request makes {len(breaking)} breaking change(s) to the {name}, "
            "but its title has no '!'. Keep it compatible (deprecate the old form and keep it "
            "working), or mark the title breaking (`feat(scope)!: ...`), end the description "
            "with 'BREAKING CHANGE: <what changed and how to migrate>' and add an upgrade note. "
            f"What counts as breaking: {CONTRACT_URL}",
            file=sys.stderr,
        )
        print("\n".join(f"  - {item}" for item in breaking), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
