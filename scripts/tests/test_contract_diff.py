"""Tests for the diff of the contract snapshots: which differences are breaking."""

import json
from pathlib import Path

import pytest

from scripts import contract_diff
from scripts.contract_diff import Change, compare, main


def _doc(items: dict, surface: str = "sdk") -> dict:
    """Build a snapshot.

    Parameters
    ----------
    items
        Its items.
    surface
        Its surface.

    Returns
    -------
    dict
        The snapshot.
    """
    return {"surface": surface, "items": items}


def _p(
    name: str, kind: str = "positional or keyword", *, required: bool = True, **more: object
) -> dict:
    """Build a parameter.

    Parameters
    ----------
    name
        Its name.
    kind
        Its kind.
    required
        Whether it is required.
    **more
        Further settings, such as ``default``.

    Returns
    -------
    dict
        The parameter.
    """
    return {"name": name, "kind": kind, "required": required, **more}


def _f(*params: dict) -> dict:
    """Build a function item.

    Parameters
    ----------
    *params
        Its parameters.

    Returns
    -------
    dict
        The item.
    """
    return {"kind": "method", "parameters": list(params)}


def _breaking(base: dict, head: dict, surface: str = "sdk") -> list[str]:
    """Compare two snapshots' items and list the breaking differences.

    Parameters
    ----------
    base
        The base's items.
    head
        The head's items.
    surface
        The surface.

    Returns
    -------
    list of str
        Each breaking difference, as printed.
    """
    return [str(c) for c in compare(_doc(base, surface), _doc(head, surface)) if c.breaking]


def _additive(base: dict, head: dict, surface: str = "sdk") -> list[str]:
    """Compare two snapshots' items and list the additive differences.

    Parameters
    ----------
    base
        The base's items.
    head
        The head's items.
    surface
        The surface.

    Returns
    -------
    list of str
        Each additive difference, as printed.
    """
    changes = compare(_doc(base, surface), _doc(head, surface))
    return [str(c) for c in changes if not c.breaking and not c.review]


def _review(base: dict, head: dict, surface: str = "sdk") -> list[str]:
    """Compare two snapshots' items and list the differences that need a person's review.

    Parameters
    ----------
    base
        The base's items.
    head
        The head's items.
    surface
        The surface.

    Returns
    -------
    list of str
        Each difference that is neither breaking nor additive, as printed.
    """
    return [str(c) for c in compare(_doc(base, surface), _doc(head, surface)) if c.review]


def test_a_removed_name_is_breaking() -> None:
    """A method, command, setting or key that goes away breaks whoever used it."""
    assert _breaking({"lakana.Client.x": _f()}, {}) == ["lakana.Client.x: removed"]
    assert _additive({}, {"lakana.Client.x": _f()}) == ["lakana.Client.x: added"]


def test_a_parameter_made_required_is_breaking() -> None:
    """A call that left it out stops working; the opposite is additive."""
    optional = _f(_p("a"), _p("b", "keyword only", required=False, default="None"))
    required = _f(_p("a"), _p("b", "keyword only"))
    assert _breaking({"f": optional}, {"f": required}) == ["f: parameter `b`: now required"]
    assert _additive({"f": required}, {"f": optional}) == ["f: parameter `b`: now optional"]


def test_a_moved_positional_parameter_is_breaking() -> None:
    """A positional call then passes its values to other parameters."""
    before = _f(_p("a"), _p("b"))
    after = _f(_p("b"), _p("a"))
    assert _breaking({"f": before}, {"f": after}) == [
        "f: parameter `a`: moved from position 1 to 2",
        "f: parameter `b`: moved from position 2 to 1",
    ]
    inserted = _f(_p("a"), _p("new", required=False, default="1"), _p("b"))
    assert _breaking({"f": before}, {"f": inserted}) == [
        "f: parameter `b`: moved from position 2 to 3"
    ]


def test_a_parameter_that_loses_a_way_to_be_passed_is_breaking() -> None:
    """Positional to keyword-only and the reverse each break one kind of call."""
    assert _breaking({"f": _f(_p("a"))}, {"f": _f(_p("a", "keyword only"))}) == [
        "f: parameter `a`: can no longer be passed by position"
    ]
    assert _breaking({"f": _f(_p("a"))}, {"f": _f(_p("a", "positional only"))}) == [
        "f: parameter `a`: can no longer be passed by keyword"
    ]
    widened = _additive({"f": _f(_p("a", "keyword only"))}, {"f": _f(_p("a"))})
    assert widened == []


def test_a_new_keyword_only_parameter_is_additive() -> None:
    """With a default, no call changes."""
    before = _f(_p("a"))
    after = _f(_p("a"), _p("b", "keyword only", required=False, default="None"))
    assert _breaking({"f": before}, {"f": after}) == []
    assert _additive({"f": before}, {"f": after}) == ["f: parameter `b`: added"]


def test_a_new_required_parameter_is_breaking() -> None:
    """Every call that existed lacks it."""
    after = _f(_p("a"), _p("b", "keyword only"))
    assert _breaking({"f": _f(_p("a"))}, {"f": after}) == ["f: parameter `b`: added as required"]


def test_a_removed_parameter_is_breaking() -> None:
    """A call that passed it fails."""
    assert _breaking({"f": _f(_p("a"), _p("b"))}, {"f": _f(_p("a"))}) == [
        "f: parameter `b`: removed"
    ]


def test_a_changed_default_is_breaking() -> None:
    """A call that left it out now does something else."""
    before = _f(_p("a", required=False, default="1"))
    after = _f(_p("a", required=False, default="2"))
    assert _breaking({"f": before}, {"f": after}) == ["f: parameter `a`: default 1 is now 2"]
    setting = {"type": "whole number", "default": "5", "required": False, "readers": ["server"]}
    assert _breaking({"S": setting}, {"S": {**setting, "default": "6"}}, "settings") == [
        "S: default 5 is now 6"
    ]


def test_an_object_default_that_only_gains_keys_is_additive() -> None:
    """Every key that was there keeps its value, so nothing that read it changes."""
    before = {"type": ["object"], "required": False, "default": {"a": 1, "n": {"x": 1}}}
    after = {**before, "default": {"a": 1, "n": {"x": 1, "y": 2}, "b": []}}
    items = ({"k": before}, {"k": after}, "project-files")
    assert _breaking(*items) == []
    assert _additive(*items) == ["k: default gains `n.y`, `b`"]
    empty = {**before, "default": {}}
    assert _additive({"k": empty}, {"k": {**empty, "default": {"a": 1}}}, "project-files") == [
        "k: default gains `a`"
    ]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ({"a": 1}, {"b": 1}),
        ({"a": 1}, {"a": 2, "b": 1}),
        ({"a": {"x": 1}}, {"a": {"y": 1}, "b": 1}),
        ({"a": {"x": 1}}, {"a": 1, "b": 1}),
        ({"a": 1}, [1]),
        ({"a": 1}, None),
        ({"a": [1]}, {"a": [1, 2], "b": 1}),
        ({"a": {"x": 1}}, {"a": {"x": [1]}, "b": 1}),
    ],
)
def test_an_object_default_that_loses_or_changes_a_key_is_breaking(
    old: object, new: object
) -> None:
    """A key removed or with another value changes what reading the default gives."""
    before = {"type": ["object"], "required": False, "default": old}
    breaking = _breaking({"k": before}, {"k": {**before, "default": new}}, "project-files")
    assert len(breaking) == 1
    assert "is now" in breaking[0]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (1, True),
        (1, 1.0),
        (0, False),
        (True, 1.0),
        ([1], [True]),
        ({"a": 1}, {"a": True}),
        ({"a": {"x": 0}}, {"a": {"x": False}}),
    ],
)
def test_a_default_that_changes_its_json_type_is_breaking(old: object, new: object) -> None:
    """``1``, ``true`` and ``1.0`` are equal in Python but not in JSON, nested too (#1056)."""
    before = {"type": ["object", "integer", "array"], "required": False, "default": old}
    breaking = _breaking({"k": before}, {"k": {**before, "default": new}}, "project-files")
    assert breaking == [f"k: default {json.dumps(old)} is now {json.dumps(new)}"]
    param = _f(_p("a", required=False, default=old))
    assert _breaking({"f": param}, {"f": _f(_p("a", required=False, default=new))}) == [
        f"f: parameter `a`: default {json.dumps(old)} is now {json.dumps(new)}"
    ]


def test_a_default_that_gains_keys_but_changes_a_type_inside_is_breaking() -> None:
    """`_gained_keys` compares the kept keys type-aware as well."""
    before = {"type": ["object"], "required": False, "default": {"a": 1, "n": {"x": 1}}}
    for changed in ({"a": True, "b": 2}, {"a": 1, "n": {"x": 1.0, "y": 2}}):
        breaking = _breaking({"k": before}, {"k": {**before, "default": changed}}, "project-files")
        assert len(breaking) == 1 and "is now" in breaking[0]
    same = {"a": 1, "n": {"x": 1}, "b": 2}
    assert _additive({"k": before}, {"k": {**before, "default": same}}, "project-files") == [
        "k: default gains `b`"
    ]


def test_an_allowed_value_that_changes_its_json_type_is_a_removal_and_an_addition() -> None:
    """``1`` → ``true`` among the allowed values is not the same value either."""
    before = {"type": ["integer", "boolean"], "required": False, "values": [1, 2]}
    after = {**before, "values": [True, 2]}
    items = ({"k": before}, {"k": after}, "project-files")
    assert _breaking(*items) == ["k: value `1` removed"]
    assert _additive(*items) == ["k: value `true` added"]


def test_a_changed_annotation_needs_review() -> None:
    """``X`` → ``X | None`` may widen or narrow: neither breaking nor additive (#1044)."""
    before = {
        "kind": "method",
        "parameters": [_p("a", annotation="int"), _p("b", annotation="str")],
        "returns": "Table",
    }
    after = {
        "kind": "method",
        "parameters": [_p("a", annotation="int | None"), _p("b", annotation="str")],
        "returns": "Table | None",
    }
    assert _breaking({"f": before}, {"f": after}) == []
    assert _additive({"f": before}, {"f": after}) == []
    assert _review({"f": before}, {"f": after}) == [
        "f: returns `Table` is now `Table | None`",
        "f: parameter `a`: type `int` is now `int | None`",
    ]
    fields = {"kind": "data class", "fields": [_p("x", "keyword only", annotation="int")]}
    changed = {"kind": "data class", "fields": [_p("x", "keyword only", annotation="float")]}
    assert _review({"D": fields}, {"D": changed}) == ["D: field `x`: type `int` is now `float`"]
    prop = {"kind": "property", "returns": "str"}
    assert _review({"p": prop}, {"p": {**prop, "returns": "bytes"}}) == [
        "p: returns `str` is now `bytes`"
    ]


def test_an_annotation_only_the_head_holds_is_not_compared() -> None:
    """A snapshot from before #1044 holds no annotation; adding them is no change of type."""
    before = _f(_p("a"))
    after = {**_f(_p("a", annotation="int")), "returns": "None"}
    assert compare(_doc({"f": before}), _doc({"f": after})) == []


def test_an_annotation_only_the_base_holds_needs_review_as_removed() -> None:
    """Once the snapshot holds types, one that disappears is a change a person checks."""
    before = {**_f(_p("a", annotation="int")), "returns": "None"}
    after = _f(_p("a"))
    assert _breaking({"f": before}, {"f": after}) == []
    assert _additive({"f": before}, {"f": after}) == []
    assert _review({"f": before}, {"f": after}) == [
        "f: returns `None` removed",
        "f: parameter `a`: type `int` removed",
    ]


def test_a_field_of_a_data_class_is_compared_by_name_not_position() -> None:
    """D2: build a data class by keyword; a new field may come in any position."""
    before = {"kind": "data class", "fields": [_p("a", "keyword only"), _p("b", "keyword only")]}
    after = {
        "kind": "data class",
        "fields": [
            _p("c", "keyword only", required=False, default="None"),
            _p("b", "keyword only"),
            _p("a", "keyword only"),
        ],
    }
    assert _breaking({"D": before}, {"D": after}) == []
    assert _additive({"D": before}, {"D": after}) == ["D: field `c`: added"]
    assert _breaking({"D": before}, {"D": {"kind": "data class", "fields": []}}) == [
        "D: field `a`: removed",
        "D: field `b`: removed",
    ]


def _cmd(*options: dict, arguments: list | None = None) -> dict:
    """Build a command item.

    Parameters
    ----------
    *options
        Its options.
    arguments
        Its arguments.

    Returns
    -------
    dict
        The item.
    """
    return {"kind": "command", "arguments": arguments or [], "options": list(options)}


def _opt(*spellings: str, required: bool = False, default: object = None, **more: object) -> dict:
    """Build an option.

    Parameters
    ----------
    *spellings
        Its spellings.
    required
        Whether it is required.
    default
        Its default.
    **more
        Further settings.

    Returns
    -------
    dict
        The option.
    """
    return {"spellings": list(spellings), "required": required, "default": default, **more}


def test_a_removed_option_spelling_is_breaking() -> None:
    """A script that typed the old spelling fails; a new spelling is additive."""
    before = {"lakana x": _cmd(_opt("--env", "-e"))}
    after = {"lakana x": _cmd(_opt("--env", "--environment"))}
    assert _breaking(before, after, "cli") == ["lakana x: option `--env`: spelling `-e` removed"]
    assert _additive(before, after, "cli") == [
        "lakana x: option `--env`: spelling `--environment` added"
    ]


def test_a_removed_option_is_breaking_and_a_new_one_is_additive_unless_required() -> None:
    """Options are matched by any spelling they share."""
    before = {"lakana x": _cmd(_opt("--a"))}
    assert _breaking(before, {"lakana x": _cmd()}, "cli") == ["lakana x: option `--a`: removed"]
    after = {"lakana x": _cmd(_opt("--a"), _opt("--b"), _opt("--c", required=True))}
    assert _breaking(before, after, "cli") == ["lakana x: option `--c`: added as required"]
    assert _additive(before, after, "cli") == ["lakana x: option `--b`: added"]


def test_an_option_compares_its_default_values_and_requirement() -> None:
    """The same rules as a parameter's."""
    before = {"lakana x": _cmd(_opt("--a", default=1, values=["p", "q"]))}
    after = {"lakana x": _cmd(_opt("--a", required=True, default=2, values=["p"], hidden=True))}
    assert _breaking(before, after, "cli") == [
        "lakana x: option `--a`: now required",
        "lakana x: option `--a`: value `q` removed",
    ]


def test_a_flag_that_takes_a_value_or_a_value_option_turned_flag_is_breaking() -> None:
    """`--all --repo x` reads `--repo` as the value of a former flag; the reverse drops a value."""
    flag = {"lakana x": _cmd(_opt("--all", default=False, flag=True))}
    valued = {"lakana x": _cmd(_opt("--all", default=False))}
    assert _breaking(flag, valued, "cli") == ["lakana x: option `--all`: now takes a value"]
    assert _breaking(valued, flag, "cli") == ["lakana x: option `--all`: now a flag"]


def test_an_option_that_can_no_longer_be_repeated_is_breaking() -> None:
    """`--status a --status b` stops working; gaining `repeatable` is additive."""
    many = {"lakana x": _cmd(_opt("--status", repeatable=True))}
    one = {"lakana x": _cmd(_opt("--status"))}
    assert _breaking(many, one, "cli") == ["lakana x: option `--status`: no longer repeatable"]
    assert _breaking(one, many, "cli") == []
    assert _additive(one, many, "cli") == ["lakana x: option `--status`: now repeatable"]


def test_an_argument_that_can_no_longer_be_repeated_is_breaking() -> None:
    """`lakana x a b` stops working when the argument takes one value."""
    arg = {"name": "names", "kind": "positional", "required": False, "default": None}
    many = {"lakana x": _cmd(arguments=[{**arg, "repeatable": True}])}
    one = {"lakana x": _cmd(arguments=[arg])}
    assert _breaking(many, one, "cli") == ["lakana x: argument `names`: no longer repeatable"]


def test_a_moved_or_added_argument_is_compared_by_position() -> None:
    """An argument is typed by position, like a positional parameter."""
    arg = {"kind": "positional", "required": True, "default": None}
    before = {"lakana x": _cmd(arguments=[{"name": "a", **arg}])}
    after = {
        "lakana x": _cmd(arguments=[{"name": "b", **arg, "required": False}, {"name": "a", **arg}])
    }
    assert _breaking(before, after, "cli") == ["lakana x: argument `a`: moved from position 1 to 2"]


def test_a_removed_exit_code_meaning_is_breaking() -> None:
    """A script that branched on the code for that error no longer sees it."""
    before = {"exit code 9": {"kind": "exit code", "meaning": ["JobStarts", "QueryFailed"]}}
    after = {"exit code 9": {"kind": "exit code", "meaning": ["QueryFailed"]}}
    assert _breaking(before, after, "cli") == ["exit code 9: meaning `JobStarts` removed"]
    assert _additive(after, before, "cli") == ["exit code 9: meaning `JobStarts` added"]


def test_a_removed_setting_is_breaking() -> None:
    """An instance that sets it is no longer configured the same way."""
    setting = {"type": "text", "default": "x", "required": False, "readers": ["server", "worker"]}
    assert _breaking({"LAKANA_X": setting}, {}, "settings") == ["LAKANA_X: removed"]
    assert _breaking(
        {"LAKANA_X": {**setting, "old_names": ["LAKANA_Y"]}}, {"LAKANA_X": setting}, "settings"
    ) == ["LAKANA_X: old name `LAKANA_Y` removed"]
    assert _breaking(
        {"LAKANA_X": setting}, {"LAKANA_X": {**setting, "readers": ["server"]}}, "settings"
    ) == ["LAKANA_X: reader `worker` removed"]
    assert _breaking(
        {"LAKANA_X": setting}, {"LAKANA_X": {**setting, "type": "path"}}, "settings"
    ) == ["LAKANA_X: type text is now path"]


def test_a_setting_renamed_the_documented_way_is_additive() -> None:
    """`RenamedSetting` keeps the old name read: the old item goes, the new one lists it."""
    setting = {"type": "text", "default": "x", "required": False, "readers": ["server"]}
    before = {"LAKANA_OLD": setting}
    after = {"LAKANA_NEW": {**setting, "old_names": ["LAKANA_OLD"]}}
    assert _breaking(before, after, "settings") == []
    assert _additive(before, after, "settings") == [
        "LAKANA_OLD: renamed to `LAKANA_NEW`; the old name is still read",
        "LAKANA_NEW: added",
    ]
    assert _breaking(after, {"LAKANA_NEW": setting}, "settings") == [
        "LAKANA_NEW: old name `LAKANA_OLD` removed"
    ]


def test_a_new_required_setting_or_key_is_breaking() -> None:
    """An instance or a project that worked lacks it; a new key under a new section does not."""
    assert _breaking({}, {"LAKANA_X": {"required": True}}, "settings") == [
        "LAKANA_X: added as required"
    ]
    files = "project-files"
    assert _breaking({"f:a": {}}, {"f:a": {}, "f:a.b": {"required": True}}, files) == [
        "f:a.b: added as required"
    ]
    assert _breaking({}, {"f:a": {"required": False}, "f:a.b": {"required": True}}, files) == []
    assert _breaking({}, {"f:top": {"required": True}}, files) == ["f:top: added as required"]
    assert _breaking({"f:a[]": {}}, {"f:a[]": {}, "f:a[].x": {"required": True}}, files) == [
        "f:a[].x: added as required"
    ]
    assert _breaking({"f:*": {}}, {"f:*": {}, "f:*.x": {"required": True}}, files) == [
        "f:*.x: added as required"
    ]
    assert _breaking({"f:a": {}}, {"f:a": {}, "f:a[]": {"required": True}}, files) == [
        "f:a[]: added as required"
    ]


def test_a_removed_allowed_value_is_breaking() -> None:
    """A project that wrote it is refused; a new value is additive (open lists)."""
    before = {"lakana.yaml:x": {"type": ["string"], "required": False, "values": ["a", "b"]}}
    after = {"lakana.yaml:x": {"type": ["string"], "required": False, "values": ["a", "c"]}}
    assert _breaking(before, after, "project-files") == ["lakana.yaml:x: value `b` removed"]
    assert _additive(before, after, "project-files") == ["lakana.yaml:x: value `c` added"]
    free = {"lakana.yaml:x": {"type": ["string"], "required": False}}
    assert _breaking(free, before, "project-files") == ["lakana.yaml:x: now accepts only `a`, `b`"]
    assert _additive(before, free, "project-files") == ["lakana.yaml:x: accepts any value"]


def test_a_narrower_type_or_bound_is_breaking_and_a_wider_one_additive() -> None:
    """A JSON type removed, a bound tightened or added, a pattern added or changed."""
    files = "project-files"
    base = {"k": {"type": ["integer", "null"], "bounds": {"maximum": 10, "minimum": 1}}}
    narrow = {"k": {"type": ["integer"], "bounds": {"maximum": 5, "minimum": 1, "maxLength": 3}}}
    assert _breaking(base, narrow, files) == [
        "k: type `null` removed",
        "k: bound maximum 10 is now 5",
        "k: new bound maxLength 3",
    ]
    wide = {"k": {"type": ["integer", "null", "string"], "bounds": {"maximum": 20}}}
    assert _breaking(base, wide, files) == []
    assert _additive(base, wide, files) == [
        "k: type `string` added",
        "k: bound maximum 10 is now 20",
        "k: bound minimum 1 removed",
    ]
    low = {"k": {"type": ["integer", "null"], "bounds": {"maximum": 10, "minimum": 3}}}
    assert _breaking(base, low, files) == ["k: bound minimum 1 is now 3"]
    patterned = {"k": {"pattern": "^a$"}}
    assert _breaking({"k": {}}, patterned, files) == ["k: new pattern ^a$"]
    assert _breaking(patterned, {"k": {"pattern": "^b$"}}, files) == ["k: pattern ^a$ is now ^b$"]
    assert _additive(patterned, {"k": {}}, files) == ["k: pattern ^a$ removed"]


def test_a_changed_kind_or_base_is_breaking() -> None:
    """A method turned property, or an error that no longer derives from the class caught."""
    assert _breaking({"x": {"kind": "method"}}, {"x": {"kind": "property"}}) == [
        "x: kind method is now property"
    ]
    assert _breaking(
        {"E": {"kind": "error", "base": "lakana.A"}}, {"E": {"kind": "error", "base": "Exception"}}
    ) == ["E: base lakana.A is now Exception"]


def test_a_changed_value_of_a_constant_is_breaking() -> None:
    """A program compares a column with ``files.SOURCE_MODIFIED``, or stores its text."""
    base = {"C": {"kind": "value", "value": "_modified"}}
    head = {"C": {"kind": "value", "value": "_changed"}}
    assert _breaking(base, head) == ["C: value '_modified' is now '_changed'"]
    assert _breaking({"C": {"kind": "value"}}, head) == []


def test_an_alias_removed_retargeted_or_turned_into_a_function_is_breaking() -> None:
    """``lakana.ml.log_metrics`` names ``lakana.log_metrics``; a caller relies on that."""
    alias = {"kind": "alias", "of": "lakana.log_metrics"}
    key = "lakana.ml.log_metrics"
    assert _breaking({key: alias}, {}) == [f"{key}: removed"]
    retargeted = {"kind": "alias", "of": "lakana.log_params"}
    assert _breaking({key: alias}, {key: retargeted}) == [
        f"{key}: of lakana.log_metrics is now lakana.log_params"
    ]
    function = {"kind": "function", "parameters": []}
    assert _breaking({key: alias}, {key: function}) == [f"{key}: kind alias is now function"]
    assert compare(_doc({key: alias}), _doc({key: dict(alias)})) == []


def test_a_deprecation_is_additive() -> None:
    """Marking a name deprecated changes no call."""
    marker = {"since": "2026-12-07", "removed_in": "1.0.0", "instead": "y"}
    assert _additive({"x": _f()}, {"x": {**_f(), "deprecated": marker}}) == [
        "x: deprecated since 2026-12-07, removed in 1.0.0; use y"
    ]
    assert _additive({"x": {**_f(), "deprecated": marker}}, {"x": _f()}) == [
        "x: no longer deprecated"
    ]


def test_text_is_neither() -> None:
    """Help, descriptions and whether help hides a name are not part of the contract."""
    before = {"x": {**_f(), "help": "Old words.", "hidden": False}}
    after = {"x": {**_f(), "help": "New words.", "hidden": True}}
    assert compare(_doc(before), _doc(after)) == []


def test_a_snapshot_of_another_surface_is_refused() -> None:
    """Comparing the SDK with the CLI is a mistake of the caller."""
    with pytest.raises(ValueError, match="compares the sdk snapshot with the cli one"):
        compare(_doc({}, "sdk"), _doc({}, "cli"))


def test_a_change_reads_as_where_and_what() -> None:
    """The line CI prints."""
    assert str(Change(True, "lakana.Client.x", "removed")) == "lakana.Client.x: removed"


def _write(path: Path, items: dict, surface: str = "sdk") -> str:
    """Write a snapshot.

    Parameters
    ----------
    path
        Where.
    items
        Its items.
    surface
        Its surface.

    Returns
    -------
    str
        The path as text.
    """
    path.write_text(json.dumps(_doc(items, surface)))
    return str(path)


def test_a_breaking_difference_without_bang_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The title must say it, as for the REST API; with ``!`` it passes."""
    base = _write(tmp_path / "base.json", {"x": _f(), "y": _f()})
    head = _write(tmp_path / "head.json", {"y": _f(), "z": _f()})
    args = [base, head, "--require-breaking-title"]
    assert main(args, environ={"PR_TITLE": "feat(sdk): x"}) == 1
    out, err = capsys.readouterr()
    assert "Breaking changes of the Python SDK (1):\n  - x: removed" in out
    assert "Additive changes of the Python SDK (1):\n  - z: added" in out
    assert "::error::This pull request makes 1 breaking change(s) to the Python SDK" in err
    assert "https://lakana-labs.github.io/lakana/reference/stability/" in err
    assert main(args, environ={"PR_TITLE": "feat(sdk)!: x"}) == 0
    assert main([base, head], environ={}) == 0


def test_an_additive_difference_passes_and_no_difference_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Only the snapshot changes; the title needs nothing."""
    base = _write(tmp_path / "base.json", {}, "cli")
    head = _write(tmp_path / "head.json", {"lakana x": _cmd()}, "cli")
    assert main([base, head, "--require-breaking-title"], environ={"PR_TITLE": "feat: x"}) == 0
    assert "No breaking change" in capsys.readouterr().out
    assert main([head, head]) == 0
    assert "The command line did not change." in capsys.readouterr().out


def test_a_change_that_needs_review_is_shown_and_never_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CI shows each changed type; the title needs no `!` for it."""
    method = {"kind": "method", "parameters": [_p("a", annotation="int")], "returns": "int"}
    base = _write(tmp_path / "base.json", {"f": method})
    head = _write(tmp_path / "head.json", {"f": {**method, "returns": "int | None"}})
    assert main([base, head, "--require-breaking-title"], environ={"PR_TITLE": "feat: x"}) == 0
    out = capsys.readouterr().out
    assert "Changes of the Python SDK that need review (1):\n  - f: returns `int` is now" in out
    assert "::notice::1 change(s) to the Python SDK need review" in out
    assert "No breaking change" not in out
    assert out.rstrip().endswith(
        "Nothing breaking by the rules the check knows; the snapshot is all this needs once a "
        "reviewer has judged the type change(s) above against the stability page."
    )


def test_a_missing_base_is_not_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The pull request that adds a snapshot has nothing to compare it with."""
    head = _write(tmp_path / "head.json", {})
    assert main([str(tmp_path / "none.json"), head, "--require-breaking-title"]) == 0
    assert "nothing to compare it with" in capsys.readouterr().out


def test_a_missing_or_broken_head_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Each names the file and the next step."""
    base = _write(tmp_path / "base.json", {})
    assert main([base, str(tmp_path / "none.json")]) == 1
    assert "no such file. Generate it with `uv run python scripts/generate_reference.py`" in (
        capsys.readouterr().err
    )
    broken = tmp_path / "broken.json"
    broken.write_text("{")
    assert main([base, str(broken)]) == 1
    assert f"::error::{broken} is not a contract snapshot" in capsys.readouterr().err
    other = _write(tmp_path / "other.json", {}, "cli")
    assert main([base, other]) == 1
    assert "compares the sdk snapshot with the cli one" in capsys.readouterr().err
    listed = tmp_path / "list.json"
    listed.write_text("[]")
    assert main([base, str(listed)]) == 1
    assert "is not a contract snapshot" in capsys.readouterr().err


def test_every_surface_has_a_name_for_people() -> None:
    """The messages name the surface as the stability page does."""
    assert set(contract_diff.SURFACE_NAMES) == {"sdk", "cli", "settings", "project-files", "mcp"}


def test_the_script_uses_only_the_standard_library() -> None:
    """CI runs it with a bare Python, without the project installed."""
    import ast
    import sys

    tree = ast.parse(Path(contract_diff.__file__).read_text())
    imported = {
        (node.module or "").partition(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    } | {
        alias.name.partition(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert imported <= set(sys.stdlib_module_names) | {"__future__"}


def _tool(
    *params: dict,
    read_only: bool = True,
    offered: bool = True,
    empty: tuple[str, ...] = (),
    allow: tuple[str, ...] = (),
    **answer: list[str],
) -> dict:
    """Build a tool for AI agents, called ``t``.

    Parameters
    ----------
    *params
        Its parameters.
    read_only
        Whether it only reads.
    offered
        Whether it is offered with ``--metadata-only``.
    empty
        The fields of its answer that option leaves empty.
    allow
        The values of ``--allow`` that offer it.
    **answer
        The types of each field of its answer.

    Returns
    -------
    dict
        The snapshot's items.
    """
    return {
        "t": {
            "kind": "tool",
            "read_only": read_only,
            "with_metadata_only": offered,
            "null_with_metadata_only": list(empty),
            "with_allow": list(allow),
            "parameters": list(params),
            "answer": answer,
        }
    }


_LIMIT = _p("limit", "keyword only", required=False, default=20, type=["integer"])


@pytest.mark.parametrize(
    ("before", "after", "what"),
    [
        (_tool(), {}, "t: removed"),
        (_tool(_LIMIT), _tool(), "t: parameter `limit`: removed"),
        (
            _tool(),
            _tool(_p("env", "keyword only", type=["string"])),
            "t: parameter `env`: added as required",
        ),
        (_tool(_LIMIT), _tool({**_LIMIT, "required": True}), "t: parameter `limit`: now required"),
        (
            _tool(_LIMIT),
            _tool({**_LIMIT, "default": 10}),
            "t: parameter `limit`: default 20 is now 10",
        ),
        (
            _tool({**_LIMIT, "bounds": {"maximum": 100}}),
            _tool({**_LIMIT, "bounds": {"maximum": 50}}),
            "t: parameter `limit`: bound maximum 100 is now 50",
        ),
        (
            _tool({**_LIMIT, "type": ["integer", "null"]}),
            _tool(_LIMIT),
            "t: parameter `limit`: type `null` removed",
        ),
        (_tool(name=["string"]), _tool(), "t: answer `name`: removed"),
        (
            _tool(name=["string"]),
            _tool(name=["null", "string"]),
            "t: answer `name`: may now be `null`",
        ),
        (_tool(), _tool(read_only=False), "t: no longer only reads"),
        (_tool(), _tool(offered=False), "t: no longer offered with --metadata-only"),
        (_tool(offered=False), _tool(), "t: now offered with --metadata-only"),
        (
            _tool(empty=("error",)),
            _tool(),
            "t: answer `error`: no longer left empty with --metadata-only",
        ),
        (_tool(), _tool(allow=("a", "b")), "t: now needs --allow a or b"),
        (_tool(allow=("a",)), _tool(), "t: now offered without --allow"),
        (_tool(allow=("a", "b")), _tool(allow=("a",)), "t: no longer offered with --allow b"),
        (_tool(allow=("a",)), _tool(allow=("a", "b")), "t: now offered with --allow b"),
    ],
)
def test_what_breaks_an_agent_is_breaking(before: dict, after: dict, what: str) -> None:
    """One case per rule of the tools for AI agents."""
    assert _breaking(before, after, "mcp") == [what]


@pytest.mark.parametrize(
    ("before", "after", "what"),
    [
        ({}, _tool(), "t: added"),
        ({}, _tool(allow=("a",)), "t: added"),
        (_tool(), _tool(_LIMIT), "t: parameter `limit`: added"),
        (_tool(), _tool(name=["string"]), "t: answer `name`: added"),
        (
            _tool(name=["null", "string"]),
            _tool(name=["string"]),
            "t: answer `name`: is no longer `null`",
        ),
        (_tool(read_only=False), _tool(), "t: now only reads"),
        (
            _tool(),
            _tool(empty=("error",)),
            "t: answer `error`: now left empty with --metadata-only",
        ),
    ],
)
def test_what_an_agent_can_ignore_is_additive(before: dict, after: dict, what: str) -> None:
    """The same places, changed so that every earlier call and reader still works."""
    assert _breaking(before, after, "mcp") == []
    assert _additive(before, after, "mcp") == [what]


def test_a_snapshot_from_before_the_option_is_not_compared_for_it() -> None:
    before = _tool()
    for name in ("with_metadata_only", "null_with_metadata_only", "with_allow"):
        del before["t"][name]
    after = _tool(offered=False, empty=("error",), allow=("a",))
    assert _breaking(before, after, "mcp") == []
    assert _additive(before, after, "mcp") == []
