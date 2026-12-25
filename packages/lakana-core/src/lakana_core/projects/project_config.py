"""The strict `lakana.yaml` model and its per-environment deep merge."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfoNotFoundError

import pydantic
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictBool,
    field_validator,
)

from lakana_core.errors import ValidationError
from lakana_core.identifiers import (
    HIDDEN_CHARACTER_CATEGORIES,
    NOTIFY_FORMATS,
    is_secret_name,
    shown,
    validate_path_component,
)
from lakana_core.jobs.cron import validate_cron_can_fire, validate_cron_syntax
from lakana_core.jobs.tz import load_zone
from lakana_core.languages import language_problem
from lakana_core.projects.credential_scan import MAX_ALLOW_PATTERN_CHARS, MAX_ALLOW_PATTERNS
from lakana_core.projects.health import normalize_health
from lakana_core.projects.issues import UNNAMED_TARGET, ProjectIssue, ProjectValidationError
from lakana_core.projects.layers import LayersConfig, layer_config_issues
from lakana_core.projects.limits import DeployLimits
from lakana_core.projects.yaml_loader import (
    KeyLines,
    YamlError,
    key_line,
    load_yaml,
    may_quote_a_name,
    shown_key,
)

INCREMENTAL_REMOVED = (
    "`incremental` is no longer a value: `materialize` says what the asset is, `table` or `view`, "
    "and `write` says how a run changes a table. Write `write: append` and name the column with "
    "`watermark:`"
)
"""Why ``materialize: incremental`` is refused. The word stays reserved: it is never given another
meaning."""


def _refuse_incremental(value: object) -> object:
    """Refuse the removed ``incremental``, naming what replaces it.

    Parameters
    ----------
    value
        The raw value of a `materialize`.

    Returns
    -------
    object
        `value`, for the type check that follows.

    Raises
    ------
    ValueError
        If it is ``incremental``.
    """
    if value == "incremental":
        raise ValueError(INCREMENTAL_REMOVED)
    return value


Materialize = Annotated[Literal["table", "view"], BeforeValidator(_refuse_incremental)]
"""What an asset is: a table or a view."""

RequiredField = Literal["description", "owner", "tags"]
"""A front-matter field `requirements.fields` may demand."""

_DURATION = re.compile(r"\A(?:([0-9]+)h)?(?:([0-9]+)m)?(?:([0-9]+)s)?\Z")
_DURATION_HINT = "a duration is a whole number of seconds or like '90s', '5m', '1h30m'"


def parse_duration(value: object) -> int:
    """Turn a duration from YAML into seconds.

    Parameters
    ----------
    value
        An integer number of seconds, or a string of ``<n>h``, ``<n>m`` and
        ``<n>s`` parts in that order.

    Returns
    -------
    int
        Seconds.

    Raises
    ------
    ValueError
        For anything else, including booleans, floats and negative numbers.
        Pydantic reports it as a field error.
    """
    if isinstance(value, bool):
        raise ValueError(_DURATION_HINT)
    if isinstance(value, int):
        if value < 0:
            raise ValueError(_DURATION_HINT)
        return value
    if isinstance(value, str) and value:
        match = _DURATION.match(value)
        if match is not None:
            hours, minutes, seconds = (int(part or 0) for part in match.groups())
            return hours * 3600 + minutes * 60 + seconds
    raise ValueError(_DURATION_HINT)


MAX_RETRIES = 10_000
"""The largest `retries` a repository may ask for; keeps every count printable."""

MAX_DURATION_SECONDS = 31_536_000
"""The largest duration a repository may ask for: one year."""

Duration = Annotated[int, BeforeValidator(parse_duration), Field(ge=0, le=MAX_DURATION_SECONDS)]
"""A duration of zero or more seconds (`retry_delay`)."""

PositiveDuration = Annotated[
    int, BeforeValidator(parse_duration), Field(gt=0, le=MAX_DURATION_SECONDS)
]
"""A duration of at least one second (`timeout`)."""


class StrictModel(BaseModel):
    """Base for every repository-content model: unknown keys are errors, instances frozen."""

    model_config = ConfigDict(extra="forbid", frozen=True)


_FREE_TEXT_ALLOWED_CONTROLS = ("\n", "\t")
_BIDI_CONTROLS = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e") | frozenset(
    chr(code) for code in range(0x2066, 0x206A)
)

IDENTIFIER_MESSAGE = "must not contain a control, format or surrogate character or a line separator"
FREE_TEXT_MESSAGE = (
    "must not contain a surrogate, a control character other than a newline or tab, "
    "a bidirectional control or a line separator"
)


def unsafe_identifier(text: str) -> bool:
    """Say whether an identifier-like string cannot be stored or rendered faithfully.

    Parameters
    ----------
    text
        An owner, tag, key or table name from a repository file.

    Returns
    -------
    bool
        True if it has a control, format or surrogate character or a line or
        paragraph separator, which could forge lines in rendered issues.
    """
    return any(unicodedata.category(char) in HIDDEN_CHARACTER_CATEGORIES for char in text)


def checked_text(
    value: str,
    *,
    limit: int,
    one_line: bool = False,
    empty: str = "must not be empty",
) -> str:
    """Apply the rules of a header's free text: not empty, short, safe.

    Parameters
    ----------
    value
        The text as written.
    limit
        The most characters it may have once stripped.
    one_line
        Whether it must not span lines.
    empty
        The message for a text that is empty once stripped.

    Returns
    -------
    str
        `value` without surrounding whitespace.

    Raises
    ------
    ValueError
        For the first rule it breaks, in that order.
    """
    text = value.strip()
    if not text:
        raise ValueError(empty)
    if one_line and "\n" in text:
        raise ValueError("must be one line")
    if len(text) > limit:
        raise ValueError(f"must be at most {limit} characters")
    if unsafe_free_text(value):
        raise ValueError(FREE_TEXT_MESSAGE)
    return text


MAX_LABEL_CHARS = 100
"""The most characters a label may have: a table's, a column's or a measure's, in any language."""

MAX_DESCRIPTION_CHARS = 4000
"""The most characters of a description where Lakana limits one: a measure's, a translation's and
an edit's through the API."""


def checked_label(value: str) -> str:
    """Apply the rules of a label: one line, at most `MAX_LABEL_CHARS`, not empty, safe.

    Parameters
    ----------
    value
        The label as written.

    Returns
    -------
    str
        `value` without surrounding whitespace.

    Raises
    ------
    ValueError
        For the first rule it breaks, with `checked_text`'s texts.
    """
    return checked_text(value, limit=MAX_LABEL_CHARS, one_line=True)


def unsafe_free_text(text: str) -> bool:
    """Say whether a description is unsafe to store or render.

    Newlines, tabs, ZWNJ and ZWJ (emoji sequences, Persian) are fine.

    Parameters
    ----------
    text
        A description from a repository file.

    Returns
    -------
    bool
        True if it has a surrogate, a control character other than a newline
        or tab, a bidirectional control or a line or paragraph separator.
    """
    for char in text:
        category = unicodedata.category(char)
        if category == "Cc":
            if char not in _FREE_TEXT_ALLOWED_CONTROLS:
                return True
        elif category in ("Cs", "Zl", "Zp") or char in _BIDI_CONTROLS:
            return True
    return False


class SafeTextModel(StrictModel):
    """A model whose `owner`, `tags` and `description` fields obey the character rules."""

    @field_validator("owner", check_fields=False)
    @classmethod
    def _owner_is_safe(cls, value: str | None) -> str | None:
        """Refuse an owner that could forge lines in rendered output.

        Parameters
        ----------
        value
            The field's value.

        Returns
        -------
        str or None
            `value`.

        Raises
        ------
        ValueError
            If it has an unsafe character.
        """
        if value is not None and unsafe_identifier(value):
            raise ValueError(f"owner {IDENTIFIER_MESSAGE}")
        return value

    @field_validator("tags", check_fields=False)
    @classmethod
    def _tags_are_safe(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        """Refuse a tag that could forge lines in rendered output.

        Parameters
        ----------
        value
            The field's value.

        Returns
        -------
        tuple of str or None
            `value`.

        Raises
        ------
        ValueError
            If a tag has an unsafe character.
        """
        if value is not None and any(unsafe_identifier(tag) for tag in value):
            raise ValueError(f"a tag {IDENTIFIER_MESSAGE}")
        return value

    @field_validator("description", check_fields=False)
    @classmethod
    def _description_is_safe(cls, value: str | None) -> str | None:
        """Refuse a description with an unsafe character.

        Parameters
        ----------
        value
            The field's value.

        Returns
        -------
        str or None
            `value`.

        Raises
        ------
        ValueError
            If it has an unsafe character.
        """
        if value is not None and unsafe_free_text(value):
            raise ValueError(f"description {FREE_TEXT_MESSAGE}")
        return value


class AssetDefaults(SafeTextModel):
    """Metadata applied to every asset unless its front-matter overrides it.

    Parameters
    ----------
    description
        Default description.
    owner
        Default owner.
    tags
        Default tags.
    materialize
        Default materialization; ``table`` when nothing sets it.
    retries
        Default number of retries after a failed attempt.
    retry_delay
        Default first retry delay; doubled per attempt.
    timeout
        Default wall-clock limit of one attempt.
    """

    description: str | None = None
    owner: str | None = None
    tags: tuple[str, ...] | None = None
    materialize: Materialize | None = None
    retries: int | None = Field(default=None, ge=0, le=MAX_RETRIES, strict=True)
    retry_delay: Duration | None = None
    timeout: PositiveDuration | None = None


class Requirements(StrictModel):
    """What every asset must satisfy for a deploy to pass.

    Parameters
    ----------
    fields
        Front-matter fields each asset must have, from its own block or
        from `defaults`.
    column_docs
        Every column of an explicit projection must be documented.
    """

    fields: tuple[RequiredField, ...] = ()
    column_docs: StrictBool = False


class ChecksDefaults(StrictModel):
    """What every data quality check does unless its own block says otherwise.

    Parameters
    ----------
    on_failure
        ``block`` (the default) or ``warn``. ``keep`` is not allowed here: it leaves failing
        data where readers find it, so it is set on a single check, never for all of them.
    """

    on_failure: Literal["block", "warn"] = "block"


def _scan_shorthand(value: object) -> object:
    """Read ``secrets_scan: warn`` or ``secrets_scan: block`` as the mapping it stands for.

    Parameters
    ----------
    value
        The value as YAML gave it.

    Returns
    -------
    object
        ``{"on_match": value}`` for a string; anything else unchanged.
    """
    return {"on_match": value} if isinstance(value, str) else value


def _allow_pattern(value: str) -> str:
    """Refuse a pattern of ``secrets_scan: allow:`` that could name no file of the repository.

    Parameters
    ----------
    value
        The pattern.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        For an empty or too long pattern, one with a hidden character or a backslash, one that
        starts with ``/`` or holds a ``..`` part.
    """
    if not value.strip():
        raise ValueError("a pattern must not be empty")
    if len(value) > MAX_ALLOW_PATTERN_CHARS:
        raise ValueError(f"a pattern is at most {MAX_ALLOW_PATTERN_CHARS} characters long")
    if unsafe_identifier(value) or "\\" in value:
        raise ValueError(
            "a pattern must not contain a backslash, a control, format or surrogate character "
            "or a line separator"
        )
    if value.startswith("/") or ".." in value.split("/"):
        raise ValueError(
            "a pattern is a path from the repository's root, such as `assets/examples/*.sql`, "
            "without a leading `/` or a `..` part"
        )
    return value


AllowPattern = Annotated[str, AfterValidator(_allow_pattern)]
"""A path or pattern of ``secrets_scan: allow:``."""


class SecretsScan(StrictModel):
    """What a deploy does with a project file that looks like it holds a credential.

    Written ``secrets_scan: block`` (or ``warn``), or as a mapping with an allow list.

    Parameters
    ----------
    on_match
        ``warn`` (the default): the deploy goes ahead and names each line. ``block``: the deploy
        is refused and names each line.
    allow
        Paths and patterns of files whose matches are not credentials (fixtures, examples): a
        match there is recorded with the deploy, never warned about, refused or hidden.
    """

    on_match: Literal["warn", "block"] = "warn"
    allow: Annotated[tuple[AllowPattern, ...], Field(max_length=MAX_ALLOW_PATTERNS)] = ()


MAX_SKOPS_TRUSTED = 200
"""The most type names ``models.skops_trusted`` lists."""
MAX_TYPE_NAME_CHARS = 256
"""The longest type name ``models.skops_trusted`` takes."""
MAX_LOAD_PICKLE = 200
"""The most model names ``models.load_pickle`` lists."""
MAX_MODEL_NAME_CHARS = 1024
"""The longest model name ``models.load_pickle`` takes."""
_TYPE_NAME = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)+\Z")


def _type_name(value: str) -> str:
    """Refuse an entry of ``models.skops_trusted`` that is not a dotted Python type name.

    Parameters
    ----------
    value
        The entry.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        If it is longer than `MAX_TYPE_NAME_CHARS` or not of the form ``module.Name``.
    """
    if len(value) > MAX_TYPE_NAME_CHARS or _TYPE_NAME.match(value) is None:
        # Not quoted: the entry may be a model's name (one meant for `load_pickle`), and the
        # refusal's place, `models.skops_trusted.<n>`, does not withhold it (#1049).
        raise ValueError(
            "lists a name that is not a dotted Python type name such as "
            '"mypackage.transformers.Clip"'
        )
    return value


def _model_name(value: str) -> str:
    """Refuse an entry of ``models.load_pickle`` that cannot be a model's dotted name.

    Parameters
    ----------
    value
        The entry.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        If it is empty, longer than `MAX_MODEL_NAME_CHARS`, holds a character a name never
        holds, or has no namespace.
    """
    if (
        not value
        or len(value) > MAX_MODEL_NAME_CHARS
        or unsafe_identifier(value)
        or "." not in value.strip(".")
    ):
        raise ValueError(
            'lists a name that is not a model\'s dotted name such as "gold.churn_model"'
        )
    return value


TypeName = Annotated[str, AfterValidator(_type_name)]
"""A dotted Python type name of ``models.skops_trusted``."""
ModelName = Annotated[str, AfterValidator(_model_name)]
"""A model's dotted name of ``models.load_pickle``."""

POINTER_PATTERN = re.compile(r"\A[a-z][a-z0-9_]{0,31}\Z")
"""A pointer's name: a lowercase letter, then up to 31 lowercase letters, digits and underscores."""
RESERVED_POINTERS = frozenset({"current", "latest"})
"""Names no pointer takes: they read as "the newest version", which a pointer is not."""
MAX_POINTERS = 16
"""The most pointers one model has in one environment."""
MAX_POINTER_MODELS = 200
"""The most models ``models.pointers`` names in one environment."""
POINTER_NAME_RULE = (
    "is not a pointer name: use 1 to 32 lowercase letters, digits and underscores, starting with "
    "a letter, such as `champion`; `current` and `latest` are not allowed"
)
"""What is wrong with a pointer's name; the issue's location ends with the name."""
TOP_LEVEL_POINTERS = (
    "`models.pointers` sets versions, and version numbers belong to one environment; move it "
    "under `environments.<env>.models.pointers`."
)
"""Why `models.pointers` is refused at the top level of `lakana.yaml`."""


def _pointer_model(value: str) -> str:
    """Refuse a key of ``models.pointers`` that cannot be a model's dotted name.

    Parameters
    ----------
    value
        The key.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        As `_model_name`, in words that fit a key.
    """
    try:
        return _model_name(value)
    except ValueError:
        raise ValueError('is not a model\'s dotted name such as "gold.churn_model"') from None


def _pointer_name(value: str) -> str:
    """Refuse a pointer name outside `POINTER_PATTERN`, or one of `RESERVED_POINTERS`.

    Parameters
    ----------
    value
        The pointer's name.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        With `POINTER_NAME_RULE`.
    """
    if POINTER_PATTERN.match(value) is None or value in RESERVED_POINTERS:
        raise ValueError(POINTER_NAME_RULE)
    return value


def _at_most_16(value: dict[str, int]) -> dict[str, int]:
    """Refuse a model with more than `MAX_POINTERS` pointers.

    Parameters
    ----------
    value
        The model's pointers.

    Returns
    -------
    dict
        `value`, unchanged.

    Raises
    ------
    ValueError
        Naming the count and the limit.
    """
    if len(value) > MAX_POINTERS:
        raise ValueError(f"has {len(value)} pointers; a model has at most {MAX_POINTERS}")
    return value


def _at_most_200(value: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
    """Refuse pointers on more than `MAX_POINTER_MODELS` models.

    Parameters
    ----------
    value
        The models' pointers.

    Returns
    -------
    dict
        `value`, unchanged.

    Raises
    ------
    ValueError
        Naming the count and the limit.
    """
    if len(value) > MAX_POINTER_MODELS:
        raise ValueError(
            f"names {len(value)} models; pointers are set on at most {MAX_POINTER_MODELS} models "
            "in one environment"
        )
    return value


PointerModel = Annotated[str, AfterValidator(_pointer_model)]
"""A model's dotted name as a key of ``models.pointers``."""
PointerName = Annotated[str, AfterValidator(_pointer_name)]
"""A pointer's name, such as ``champion``."""


def _pointer_version(value: int) -> int:
    """Refuse a pointer's version that is not a version number.

    Parameters
    ----------
    value
        The version, a whole number.

    Returns
    -------
    int
        `value`, unchanged.

    Raises
    ------
    ValueError
        For a number below 1.
    """
    if value < 1:
        raise ValueError(
            "is not a version number: versions count from 1; `lakana model version list MODEL "
            "--env ENV` shows the versions an environment has"
        )
    return value


PointerVersion = Annotated[int, Field(strict=True), AfterValidator(_pointer_version)]
"""The version a pointer names: a whole number of at least 1."""
ModelPointers = Annotated[dict[PointerName, PointerVersion], AfterValidator(_at_most_16)]
"""One model's pointers: name → version."""

TEST_NAME_PATTERN = re.compile(r"\A[a-z][a-z0-9_]{0,62}\Z")
"""An A/B test's name: a lowercase letter, then up to 62 lowercase letters, digits and
underscores."""
TEST_NAME_RULE = (
    "is not a test name: use 1 to 63 lowercase letters, digits and underscores, starting with a "
    "letter, such as `retention_jan`"
)
"""What is wrong with a test's name; the issue's location ends with `name`."""
MAX_SHARE = 5000
"""The largest share of an arm, in basis points: 50 %."""
SHARE_PATTERN = re.compile(r"\A([0-9]{1,3})(?:\.([0-9]{1,2}))? ?%\Z")
"""A share as `lakana.yaml` writes it: a percentage with up to two decimals, such as ``10%``."""
SHARE_FORMAT_RULE = (
    "is not a share: write a percentage with up to two decimals, such as `10%` or `0.5%`"
)
"""What is wrong with a share that is not a percentage."""
MAX_ARMS = 1
"""How many arms a test has besides the pointer that scoring assets act on."""
MAX_TEST_MODELS = 200
"""The most models ``models.ab_tests`` names in one environment."""
TOP_LEVEL_AB_TESTS = (
    "`models.ab_tests` starts an A/B test in one environment, beside the pointers it splits "
    "between; move it under `environments.<env>.models.ab_tests`."
)
"""Why `models.ab_tests` is refused at the top level of `lakana.yaml`."""
AB_TEST_CONFIG_INVALID = "ab_test_config_invalid"
"""The code of an `ab_tests:` entry that does not parse."""
AB_TEST_SHARE_INVALID = "ab_test_share_invalid"
"""The code of an arm's share that is not a percentage from 0.01% to 50%."""


def _test_name(value: str) -> str:
    """Refuse a test name outside `TEST_NAME_PATTERN`.

    Parameters
    ----------
    value
        The test's name.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        With `TEST_NAME_RULE`.
    """
    if TEST_NAME_PATTERN.match(value) is None:
        raise ValueError(TEST_NAME_RULE)
    return value


def _share(value: object) -> int:
    """Read an arm's share, such as ``10%``, as basis points.

    Parameters
    ----------
    value
        The share as YAML gave it: a string, since YAML reads ``10%`` as one.

    Returns
    -------
    int
        Basis points, from 1 (0.01 %) to `MAX_SHARE` (50 %).

    Raises
    ------
    ValueError
        With `SHARE_FORMAT_RULE` for a value that is not a percentage (a bare number is refused,
        so ``10`` is read neither as 10 % nor as 0.1 %); for 0 %, with how a test ends; above
        50 %, with the hint to promote instead.
    """
    found = SHARE_PATTERN.match(value) if isinstance(value, str) else None
    if found is None:
        raise ValueError(SHARE_FORMAT_RULE)
    whole, decimals = found.groups()
    basis_points = int(whole) * 100 + int((decimals or "0").ljust(2, "0"))
    if basis_points == 0:
        raise ValueError(
            "is 0%; the smallest share is 0.01%, and a test ends when it leaves lakana.yaml"
        )
    if basis_points > MAX_SHARE:
        raise ValueError(
            "is above 50%; a challenger above 50% is a promotion: move the pointer instead"
        )
    return basis_points


def share_text(basis_points: int) -> str:
    """Write a share as `lakana.yaml` does.

    Parameters
    ----------
    basis_points
        The share; 1000 is 10 %.

    Returns
    -------
    str
        ``10%``, ``0.5%``, ``0.01%``: no trailing zeros.
    """
    whole, rest = divmod(basis_points, 100)
    return f"{whole}%" if not rest else f"{whole}.{rest:02d}".rstrip("0") + "%"


def _one_arm(value: dict[str, int]) -> dict[str, int]:
    """Refuse a split without exactly `MAX_ARMS` arms.

    Parameters
    ----------
    value
        Pointer → share.

    Returns
    -------
    dict
        `value`, unchanged.

    Raises
    ------
    ValueError
        Naming the count and the shape of a split.
    """
    if len(value) != MAX_ARMS:
        raise ValueError(
            f"names {len(value)} arms; an A/B test has one arm besides the pointer that scoring "
            "assets act on, such as `{challenger: 10%}`"
        )
    return value


def _at_most_200_tests(value: dict[str, object]) -> dict[str, object]:
    """Refuse tests of more than `MAX_TEST_MODELS` models.

    Parameters
    ----------
    value
        Model → test.

    Returns
    -------
    dict
        `value`, unchanged.

    Raises
    ------
    ValueError
        Naming the count and the limit.
    """
    if len(value) > MAX_TEST_MODELS:
        raise ValueError(
            f"names {len(value)} models; A/B tests run on at most {MAX_TEST_MODELS} models in "
            "one environment"
        )
    return value


TestName = Annotated[str, AfterValidator(_test_name)]
"""An A/B test's name, such as ``retention_jan``."""
Share = Annotated[int, BeforeValidator(_share), PlainSerializer(share_text, return_type=str)]
"""An arm's share: read from ``10%`` as basis points (1000), written back as ``10%``."""


class AbTestConfig(StrictModel):
    """One A/B test of a model, under ``environments.<env>.models.ab_tests.<model>``.

    Parameters
    ----------
    name
        The test's name. With the model's name it salts the assignment
        (`lakana_core.ab.assign`): the same name puts each entity in the same arm again, and a
        new name reshuffles.
    split
        The arm: the pointer whose version scores the arm, and the share of entities it takes,
        from ``0.01%`` to ``50%``, in basis points. Exactly one arm; every other entity is in
        the arm of the pointer that each scoring asset acts on.
    """

    name: TestName
    split: Annotated[dict[PointerName, Share], AfterValidator(_one_arm)]


class ModelsConfig(StrictModel):
    """`lakana.yaml`'s `models:` section: what the project trusts when it stores or loads a model.

    Parameters
    ----------
    skops_trusted
        Dotted Python type names (``mypackage.transformers.Clip``) that skops may load beyond
        its own defaults: a model holding a type outside the defaults and this list is refused
        when it is stored, and when it is loaded.
    load_pickle
        Dotted names of models this project may load when a version is stored with pickle,
        which runs code when it is loaded.
    pointers
        Named versions of the models this project trains, per model: ``{"gold.churn_model":
        {"champion": 3, "challenger": 5}}``. Version numbers belong to one environment, so
        only an environment's override sets them (`ProjectConfig` refuses them at the top
        level); a deploy checks them and records every move (`lakana_core.ml.pointers`).
    ab_tests
        The A/B test of each model this project trains, per model: ``{"gold.churn_model":
        AbTestConfig(name="retention_jan", split={"challenger": 1000})}``. Like the pointers, only
        an environment's override sets them; a deploy checks them and records every change
        (`lakana_core.ab.tests`).
    """

    skops_trusted: Annotated[tuple[TypeName, ...], Field(max_length=MAX_SKOPS_TRUSTED)] = ()
    load_pickle: Annotated[tuple[ModelName, ...], Field(max_length=MAX_LOAD_PICKLE)] = ()
    pointers: Annotated[dict[PointerModel, ModelPointers], AfterValidator(_at_most_200)] = {}
    ab_tests: Annotated[dict[PointerModel, AbTestConfig], AfterValidator(_at_most_200_tests)] = {}

    def is_default(self) -> bool:
        """Say whether the section says nothing.

        Returns
        -------
        bool
            `True` when both lists, the pointers and the A/B tests are empty.
        """
        return (
            not self.skops_trusted
            and not self.load_pickle
            and not self.pointers
            and not self.ab_tests
        )


def _cron_syntax(value: str) -> str:
    """Refuse a cron expression that is not five standard fields in range, or never fires.

    Parameters
    ----------
    value
        The ``cron`` value.

    Returns
    -------
    str
        `value`, unchanged.
    """
    validate_cron_syntax(value)
    validate_cron_can_fire(value)
    return value


def _known_time_zone(value: str) -> str:
    """Refuse a time zone the server does not know.

    Parameters
    ----------
    value
        The ``timezone`` value.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        With a hint to use an IANA name, if ``tzdata`` does not know it. A zone file that cannot
        be read is a broken install and is not caught.
    """
    try:
        load_zone(value)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"'{shown(value)}' is not a time zone this server knows. Use an IANA name such as "
            "'Europe/Berlin', 'America/New_York' or 'UTC'"
        ) from exc
    return value


def _job_name(value: str) -> str:
    """Refuse a job name that could not also be an asset name.

    Parameters
    ----------
    value
        A key of ``jobs``.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        If it is empty, has a dot, a slash or whitespace only, or has an unsafe character.
        Pydantic reports only `ValueError`, so core's `ValidationError` is converted here.
    """
    try:
        validate_path_component(value, what="A job name")
    except ValidationError as exc:
        raise ValueError(str(exc)) from exc
    if unsafe_identifier(value):
        raise ValueError(f"a job name {IDENTIFIER_MESSAGE}")
    return value


CronExpression = Annotated[str, AfterValidator(_cron_syntax)]
"""Five standard cron fields, or one of the five ``@`` shorthands."""

TimeZoneName = Annotated[str, AfterValidator(_known_time_zone)]
"""An IANA time zone name that ``tzdata`` knows."""

JobName = Annotated[str, AfterValidator(_job_name)]
"""A job's name; the rules of an asset's name segment."""


class ScheduleConfig(StrictModel):
    """When a job starts by itself.

    Parameters
    ----------
    cron
        Five standard fields (minute, hour, day of month, month, day of week) or an ``@hourly``,
        ``@daily``, ``@weekly``, ``@monthly`` or ``@yearly`` shorthand. No seconds.
    timezone
        The IANA zone ``cron`` is read in; ``UTC`` when left out.
    """

    cron: CronExpression
    timezone: TimeZoneName = "UTC"


def _secret_name(value: str) -> str:
    """Refuse a ``webhook`` that could not be the name of a secret.

    Parameters
    ----------
    value
        The ``webhook`` value; an empty one stands for a missing key.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        With the next step, if the value is empty, longer than 255 characters or has a space,
        a control character or ``:``.
    """
    if not is_secret_name(value):
        what = (
            "is missing"
            if value == ""
            else f"'{shown(value)}' is not a secret name: a name has 1 to 255 characters and no "
            "space, control character or ':'"
        )
        raise ValueError(
            f"`webhook` {what}. Give the name of a secret of the environment that holds the "
            "webhook URL, for example `webhook: team-alerts`; create it with `lakana secret "
            'create team-alerts --env ENV --values-stdin` and a JSON object with a "url"'
        )
    return value


WebhookSecret = Annotated[str, AfterValidator(_secret_name)]
"""The name of a secret of the environment; its value holds the webhook URL."""

SUPPORTED_TASK_PYTHONS = ("3.11", "3.12", "3.13", "3.14")
"""The Python versions Lakana ships a task image for (`lakana.yaml`'s `python:`)."""


def _task_python(value: object) -> object:
    """Refuse a `python:` that names no task image, before pydantic reads it as text.

    Parameters
    ----------
    value
        The raw YAML value.

    Returns
    -------
    object
        `value`, when it is one of `SUPPORTED_TASK_PYTHONS`.

    Raises
    ------
    ValueError
        For a number (YAML reads ``3.10`` as 3.1) or any other value.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        raise ValueError(
            f'write the version in quotes, such as python: "3.12": YAML reads {value} as a number'
        )
    if not isinstance(value, str) or value not in SUPPORTED_TASK_PYTHONS:
        raise ValueError(
            'must be one of "3.11", "3.12", "3.13", "3.14" (the Python versions Lakana ships a '
            f"task image for), in quotes; got '{shown(str(value))}'."
        )
    return value


TaskPython = Annotated[str, BeforeValidator(_task_python)]
"""A Python version Lakana ships a task image for."""


def _notify_format(value: str) -> str:
    """Refuse a ``format`` Lakana does not send.

    Parameters
    ----------
    value
        The ``format`` value.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        With the formats there are and an example, if `value` is not one of them.
    """
    if value not in NOTIFY_FORMATS:
        raise ValueError(
            f"'{shown(value)}' is not a message format. Use one of json, slack or teams, "
            "for example `format: slack`"
        )
    return value


NotifyFormat = Annotated[str, AfterValidator(_notify_format)]
"""The message formats a webhook can receive."""


class NotifyConfig(StrictModel):
    """Where a job reports a failed or recovered run.

    Parameters
    ----------
    webhook
        The name of a secret in the environment. The secret is a JSON object with a ``url`` and,
        to sign the ``json`` format, a ``signing_key``; the URL never appears in the
        repository.
    format
        ``json`` (a versioned object, signed when the secret has a key), ``slack`` (a plain text
        message that other chat tools also accept) or ``teams``.
    """

    webhook: WebhookSecret = Field(default="", validate_default=True)
    format: NotifyFormat = "json"


class JobConfig(StrictModel):
    """A named selection of assets, optionally started on a schedule or after each deploy.

    Parameters
    ----------
    select
        Shell globs over dotted table names, as ``lakana run --select``; at least one.
    upstream
        Add every ancestor of the matched assets, as ``lakana run --upstream``.
    downstream
        Add every descendant of the matched assets, as ``lakana run --downstream``.
    schedule
        When it starts by itself; none means it only starts by hand or through the API.
    notify
        Where a failed or recovered run is reported; none means nobody is told.
    on_deploy
        Start the job after each deploy that changes the project version of the environment,
        as the principal that deployed; off by default.
    """

    select: Annotated[list[str], Field(min_length=1)]
    upstream: StrictBool = False
    downstream: StrictBool = False
    schedule: ScheduleConfig | None = None
    notify: NotifyConfig | None = None
    on_deploy: StrictBool = False


class ScheduleOverride(StrictModel):
    """The part of a schedule an environment changes; the rest is kept.

    Only the fields the file sets are merged, so the defaults here are never used.

    Parameters
    ----------
    cron
        A new cron expression.
    timezone
        A new time zone.
    """

    cron: CronExpression = "* * * * *"
    timezone: TimeZoneName = "UTC"


class NotifyOverride(StrictModel):
    """The part of a notification an environment changes; the rest is kept.

    Only the fields the file sets are merged, so the defaults here are never used.

    Parameters
    ----------
    webhook
        Another secret.
    format
        Another message format.
    """

    webhook: WebhookSecret | None = None
    format: NotifyFormat = "json"


class JobOverride(StrictModel):
    """The part of a job an environment changes; the rest is kept.

    Only the fields the file sets are merged, so the defaults here are never used. ``schedule:
    null`` and ``notify: null`` remove the schedule or the notification in that environment.

    Parameters
    ----------
    select
        A new selection.
    upstream
        A new ``upstream``.
    downstream
        A new ``downstream``.
    schedule
        Changes to the schedule, or ``null`` for none.
    notify
        Changes to the notification, or ``null`` for none.
    on_deploy
        Whether the job starts after each deploy in this environment.
    """

    select: Annotated[list[str], Field(min_length=1)] = []
    upstream: StrictBool = False
    downstream: StrictBool = False
    schedule: ScheduleOverride | None = None
    notify: NotifyOverride | None = None
    on_deploy: StrictBool = False


class ProjectSettings(StrictModel):
    """The sections an environment override may set.

    Parameters
    ----------
    defaults
        Asset defaults.
    requirements
        Validation requirements.
    checks
        Defaults for the project's data quality checks.
    health
        The table health signals' effects for every table: ``off``, or a signal → ``warn``,
        ``block`` or ``off``; an asset's own `health:` goes over it. Read into the flat map of
        `lakana_core.projects.health.normalize_health`, with no columns.
    secrets_scan
        What a deploy does with a file that looks like it holds a credential (`SecretsScan`):
        warns by default.
    models
        What the project trusts when it stores or loads a model (`ModelsConfig`).
    """

    defaults: AssetDefaults = AssetDefaults()
    requirements: Requirements = Requirements()
    checks: ChecksDefaults = ChecksDefaults()
    health: dict[str, str] = {}
    secrets_scan: Annotated[SecretsScan, BeforeValidator(_scan_shorthand)] = SecretsScan()
    models: ModelsConfig = ModelsConfig()

    @field_validator("health", mode="before")
    @classmethod
    def _health_is_known(cls, value: object) -> dict[str, str]:
        """Read `health:` into the flat map, refusing what is not a signal or an effect.

        Parameters
        ----------
        value
            The field's value as YAML gave it.

        Returns
        -------
        dict
            The flat map without columns (`projects.health.normalize_health`).
        """
        return normalize_health(value, columns=False)


class EnvironmentOverride(ProjectSettings):
    """A partial `ProjectSettings` deep-merged over the base for one environment.

    Parameters
    ----------
    jobs
        Changes to jobs the file declares at the top level. An override cannot add a job.
    """

    jobs: dict[JobName, JobOverride] = {}


class ResolvedProjectConfig(ProjectSettings):
    """`lakana.yaml` as it applies to one environment, stored in the manifest.

    Parameters
    ----------
    repo
        The repository name the CLI uses when none is given.
    jobs
        The jobs, by name.
    """

    repo: str | None = None
    jobs: dict[JobName, JobConfig] = {}


def _language_tag(value: str) -> str:
    """Refuse a language tag that is not canonical.

    Parameters
    ----------
    value
        The tag as written.

    Returns
    -------
    str
        `value`, unchanged.

    Raises
    ------
    ValueError
        With `language_problem`'s text.
    """
    problem = language_problem(value)
    if problem is not None:
        raise ValueError(problem)
    return value


LanguageTag = Annotated[str, AfterValidator(_language_tag)]
"""A canonical BCP 47 tag of the subset `lakana_core.languages` takes."""

NEEDS_MAIN_LANGUAGE = (
    "a project with translations must say which language its asset headers are written in; add "
    "`main_language:` with that language, such as `main_language: en`, to lakana.yaml"
)
"""Why a project with `translations/` or `translations.require` needs `main_language:`."""


class TranslationsConfig(StrictModel):
    """`lakana.yaml`'s `translations:` section.

    Parameters
    ----------
    require
        Languages in which every header text must have a translation; a deploy with a gap in one
        of them is refused. Empty: a gap shows the main language.
    """

    require: tuple[LanguageTag, ...] = ()

    @field_validator("require")
    @classmethod
    def _require_is_distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Refuse a language listed twice.

        Parameters
        ----------
        value
            The validated tags.

        Returns
        -------
        tuple of str
            `value`, unchanged.

        Raises
        ------
        ValueError
            For the first repeated tag.
        """
        seen: set[str] = set()
        for tag in value:
            if tag in seen:
                raise ValueError(f"lists `{tag}` twice")
            seen.add(tag)
        return value


class ProjectConfig(ResolvedProjectConfig):
    """The whole `lakana.yaml`.

    Parameters
    ----------
    version
        The version of the file's format: `1`, the only one so far and the one meant when the key
        is missing. A later format gets a number of its own, so that an older Lakana refuses the
        file instead of misreading it. Top-level only.
    environments
        Per-environment overrides. An override for an environment that does
        not exist is allowed; only the target's is applied.
    python
        The Python version the project's Python tasks run on, one of
        `SUPPORTED_TASK_PYTHONS`; `None` runs them on the worker's own. Top-level
        only: it chooses the task image, so no environment may change it.
    main_language
        The language of the asset headers' texts; `None` means the instance's main language.
        Top-level only. Required when the project ships `translations/` or requires a language.
    translations
        `require`: languages that must translate every header text. Top-level only.
    layers
        The rules of the medallion layers (`layers.LayersConfig`), checked at every deploy;
        `None` deploys without layer rules. Top-level only, so dev and prod check the same rules.
    """

    version: Literal[1] = 1
    environments: dict[str, EnvironmentOverride] = {}
    python: TaskPython | None = None
    main_language: LanguageTag | None = None
    translations: TranslationsConfig = TranslationsConfig()
    layers: LayersConfig | None = None

    @field_validator("models")
    @classmethod
    def _no_top_level_pointers(cls, value: ModelsConfig) -> ModelsConfig:
        """Refuse `models.pointers` and `models.ab_tests` outside an environment.

        Parameters
        ----------
        value
            The top-level `models:` section.

        Returns
        -------
        ModelsConfig
            `value`, unchanged.

        Raises
        ------
        ValueError
            With `TOP_LEVEL_POINTERS`, when it names a pointer; with `TOP_LEVEL_AB_TESTS`, when
            it names a test.
        """
        if value.pointers:
            raise ValueError(TOP_LEVEL_POINTERS)
        if value.ab_tests:
            raise ValueError(TOP_LEVEL_AB_TESTS)
        return value

    @field_validator("repo")
    @classmethod
    def _repo_is_a_name(cls, value: str | None) -> str | None:
        """Refuse a `repo` that could not be a registered repository's name.

        Parameters
        ----------
        value
            The `repo:` value.

        Returns
        -------
        str or None
            The value, unchanged.

        Raises
        ------
        ValueError
            If the name is not a valid path component. Pydantic turns only
            `ValueError` into a field error, so core's `ValidationError` is
            converted here.
        """
        if value is not None:
            try:
                validate_path_component(value, what="Repository name")
            except ValidationError as exc:
                raise ValueError(str(exc)) from exc
        return value

    def resolved_for(self, environment: str) -> ResolvedProjectConfig:
        """Apply `environment`'s override, if any, over the base.

        Parameters
        ----------
        environment
            The target environment's name.

        Returns
        -------
        ResolvedProjectConfig
            Mappings merged key by key; lists and scalars replaced.

        Raises
        ------
        ProjectValidationError
            If the merge does not validate, for example a schedule left without a `cron`.
        """
        base = self.model_dump(
            exclude={"version", "environments", "python", "main_language", "translations", "layers"}
        )
        override = self.environments.get(environment)
        if override is not None:
            base = _deep_merge(base, override.model_dump(exclude_unset=True))
        try:
            return ResolvedProjectConfig.model_validate(base)
        except pydantic.ValidationError as exc:
            raise ProjectValidationError(
                pydantic_issues(exc, path="lakana.yaml", line=None)
            ) from exc


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Merge `override` into a copy of `base`, recursing into mappings.

    Parameters
    ----------
    base
        The base mapping.
    override
        The mapping whose values win.

    Returns
    -------
    dict
        A new mapping.
    """
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def normalize_source(text: str) -> str:
    """Drop a UTF-8 BOM and turn CRLF line endings into LF.

    Parameters
    ----------
    text
        File content as decoded.

    Returns
    -------
    str
        The content with Unix line endings.
    """
    return text.removeprefix("﻿").replace("\r\n", "\n")


def _loc_part(part: object) -> str:
    """Render one part of an error location on a single line.

    Parameters
    ----------
    part
        A field name, an index or a dict key from the document.

    Returns
    -------
    str
        `part`, ASCII-escaped when it has a non-printable character, so a key
        from the repository cannot start a second line, and cut to 80 characters
        with a trailing ``…`` (`shown_key`).
    """
    return shown_key(part)


_NOT_A_MAPPING = "must be a mapping of keys to values (`key: value`), not a list or a single value"
"""What `pydantic_issues` says instead of pydantic's text, which names an internal class."""

NOT_A_TEXT = (
    "must be a text; in YAML, quote a value that reads as a number, a date, `yes` or `null`"
)
"""What `pydantic_issues` says for a value that is not a string (the SDK copies it)."""

_TYPE_MESSAGES = {
    "model_type": _NOT_A_MAPPING,
    "dict_type": _NOT_A_MAPPING,
    "string_type": NOT_A_TEXT,
    "list_type": "must be a list, such as `[a, b]`; write a single item as `[a]`",
    "tuple_type": "must be a list, such as `[a, b]`; write a single item as `[a]`",
    "set_type": "must be a list, such as `[a, b]`; write a single item as `[a]`",
    "frozen_set_type": "must be a list, such as `[a, b]`; write a single item as `[a]`",
    "bool_type": "must be true or false",
    "bool_parsing": "must be true or false",
    "int_type": "must be a whole number, such as `3`",
    "int_parsing": "must be a whole number, such as `3`",
    "int_from_float": "must be a whole number, such as `3`",
}
"""pydantic's type errors, reworded to name the expected shape and how to write it."""


def pydantic_issues(
    exc: pydantic.ValidationError,
    *,
    path: str,
    line: int | None,
    text: str | None = None,
    prefix: Sequence[str] = (),
    lines: KeyLines | None = None,
) -> list[ProjectIssue]:
    """Turn a pydantic error into one issue per failing field.

    Parameters
    ----------
    exc
        The pydantic error.
    path
        The file the document came from.
    line
        The line to attach, if the document has one.
    text
        The YAML the model was built from. With it, an error without a `line` gets the line
        of the deepest key its location reaches.
    prefix
        Keys in front of every location, such as a translation file's table name; used for the
        message and the line.
    lines
        The document's key lines from its one parse; preferred over `text`, which is parsed
        again for every error.

    Returns
    -------
    list of ProjectIssue
        ``<dotted field>: <message>`` per error, with the code of a refusal that has one.
    """
    issues = []
    for error in exc.errors():
        parts = [*prefix, *(part for part in error["loc"] if part != "[key]")]
        message = error["msg"]
        if error["type"] == "value_error":  # pydantic prefixes what a validator raised
            message = message.removeprefix("Value error, ")
        elif error["type"] in _TYPE_MESSAGES:  # pydantic's own: a class name, no next step
            message = _TYPE_MESSAGES[error["type"]]
        where = line
        if where is None and lines is not None:
            where = lines.line(parts)
        elif where is None and text is not None:
            where = key_line(text, parts)
        # A validator's refusal may carry a stable code (`lakana_core.projects.drift.DriftRefusal`).
        code = getattr(error.get("ctx", {}).get("error"), "code", None)
        if code is None:
            code = _ab_test_code(parts)
        model = _model_of(parts)
        issues.append(
            ProjectIssue(
                path=path,
                line=where,
                message=f"{'.'.join(_loc_part(part) for part in parts)}: {message}",
                code=code if isinstance(code, str) else None,
                targets=() if model is None else (model,),
                withheld=None if model is None else "",
            )
        )
    return issues


def _ab_test_code(parts: Sequence[object]) -> str | None:
    """Name the code of a refusal of an entry under ``[environments.<env>.]models.ab_tests``.

    Parameters
    ----------
    parts
        The refusal's location, without pydantic's ``[key]``.

    Returns
    -------
    str or None
        `AB_TEST_SHARE_INVALID` for an arm's share (``….<model>.split.<pointer>``),
        `AB_TEST_CONFIG_INVALID` for anything else of an entry; `None` elsewhere.
    """
    names = parts[2:] if parts[:1] == ["environments"] else parts
    if list(names[:2]) != ["models", "ab_tests"]:
        return None
    share = len(names) == 5 and names[3] == "split"
    return AB_TEST_SHARE_INVALID if share else AB_TEST_CONFIG_INVALID


def _model_of(parts: Sequence[object]) -> str | None:
    """Name the model a refusal under ``[environments.<env>.]models.<key>.<model>`` tells of.

    Such a refusal names the model, so it is shown only to a reader of the failed deploy who
    may read the model, as the deploy's own refusals of pointers and A/B tests are (#1049). The
    model is looked up in the deploy's environment, the only one the run's readers are asked
    about.

    Parameters
    ----------
    parts
        The refusal's location.

    Returns
    -------
    str or None
        The model's dotted name under ``pointers`` or ``ab_tests``, when nothing below it may
        quote another name. Otherwise `UNNAMED_TARGET` when the refusal may quote a name
        anywhere in the file (`may_quote_a_name`: a key that is not one word, such as
        `gold.a: {gold.b: 1}` or a stray `models: {gold.x: …}`, a key that is a mapping, a list
        or not text, or a value refused as it was built), and `None` elsewhere.
    """
    steps = tuple(parts)
    if steps[:1] == ("environments",) and steps[2:3] == ("models",):
        rest = steps[3:]
    elif steps[:1] == ("models",):  # refused, but its keys are still read and named
        rest = steps[1:]
    else:
        rest = ()
    if (
        len(rest) > 1
        and rest[0] in ("pointers", "ab_tests")
        and isinstance(rest[1], str)
        and not may_quote_a_name(rest[2:])
    ):
        return rest[1]
    return UNNAMED_TARGET if may_quote_a_name(steps) else None


def translation_config_issues(config: ProjectConfig, *, text: str, path: str) -> list[ProjectIssue]:
    """Check `main_language:` and `translations.require` against each other.

    Parameters
    ----------
    config
        The validated configuration.
    text
        The file's content, for the line of `translations.require`.
    path
        The file's repository-relative path.

    Returns
    -------
    list of ProjectIssue
        A `require` without `main_language`, and a `require` that names the main language.
    """
    require = config.translations.require
    issues: list[ProjectIssue] = []
    if require and config.main_language is None:
        issues.append(ProjectIssue(path, None, NEEDS_MAIN_LANGUAGE))
    if config.main_language is not None and config.main_language in require:
        issues.append(
            ProjectIssue(
                path,
                key_line(text, ["translations", "require"]),
                f"translations.require: `{config.main_language}` is the main language, whose "
                "texts are the asset headers; remove it from the list",
            )
        )
    return issues


def _unknown_job_issues(raw: dict[Any, Any], *, text: str, path: str) -> list[ProjectIssue]:
    """Refuse an environment override of a job the file does not declare.

    Works on the document as parsed, so it is reported together with the other problems. Anything
    but a mapping is left to pydantic.

    Parameters
    ----------
    raw
        The parsed document.
    text
        Its YAML, for the line.
    path
        The file's path, for issues.

    Returns
    -------
    list of ProjectIssue
        One per overridden job that has no top-level declaration.
    """
    declared = raw.get("jobs")
    names = sorted(str(name) for name in declared) if isinstance(declared, dict) else []
    known = ", ".join(names)
    exists = f"the jobs in this file are: {known}" if known else "this file declares no jobs"
    environments = raw.get("environments")
    issues = []
    for environment, override in (environments if isinstance(environments, dict) else {}).items():
        overridden = override.get("jobs") if isinstance(override, dict) else None
        for name in overridden if isinstance(overridden, dict) else ():
            if not isinstance(declared, dict) or name not in declared:
                where = ("environments", environment, "jobs", name)
                issues.append(
                    ProjectIssue(
                        path,
                        key_line(text, where),
                        f"environments.{_loc_part(environment)}.jobs.{_loc_part(name)}: an "
                        f"environment can only change a job declared under `jobs:`; it cannot "
                        f"add one, and {exists}. Declare the job at the top level first.",
                    )
                )
    return issues


def _schedule_without_cron_issues(
    config: ProjectConfig, *, text: str, path: str
) -> list[ProjectIssue]:
    """Refuse an override that gives a job a schedule but no `cron`.

    Parameters
    ----------
    config
        The validated file.
    text
        Its YAML, for the line.
    path
        The file's path, for issues.

    Returns
    -------
    list of ProjectIssue
        One per override whose schedule has no `cron` of its own while the job has none to keep.
    """
    issues = []
    for environment, override in config.environments.items():
        for name, job in override.jobs.items():
            base = config.jobs.get(name)
            schedule = job.schedule
            if (
                base is not None
                and base.schedule is None
                and schedule is not None
                and "cron" not in schedule.model_fields_set
            ):
                issues.append(
                    ProjectIssue(
                        path,
                        key_line(text, ("environments", environment, "jobs", name, "schedule")),
                        f"environments.{_loc_part(environment)}.jobs.{_loc_part(name)}.schedule: "
                        f"job {_loc_part(name)!r} has no schedule to change, so this one needs a "
                        "`cron`. Add `cron:` here, or give the job a schedule under `jobs:`.",
                    )
                )
    return issues


def _notify_without_webhook_issues(
    config: ProjectConfig, *, text: str, path: str
) -> list[ProjectIssue]:
    """Refuse an override that gives a job a notification but no `webhook`.

    Parameters
    ----------
    config
        The validated file.
    text
        Its YAML, for the line.
    path
        The file's path, for issues.

    Returns
    -------
    list of ProjectIssue
        One per override whose notification has no `webhook` of its own while the job has none
        to keep.
    """
    issues = []
    for environment, override in config.environments.items():
        for name, job in override.jobs.items():
            base = config.jobs.get(name)
            notify = job.notify
            if (
                base is not None
                and base.notify is None
                and notify is not None
                and "webhook" not in notify.model_fields_set
            ):
                issues.append(
                    ProjectIssue(
                        path,
                        key_line(text, ("environments", environment, "jobs", name, "notify")),
                        f"environments.{_loc_part(environment)}.jobs.{_loc_part(name)}.notify: "
                        f"job {_loc_part(name)!r} has no notification to change, so this one "
                        "needs a `webhook`. Add `webhook:` here, or give the job a `notify:` "
                        "under `jobs:`.",
                    )
                )
    return issues


_KEEP_AS_DEFAULT = (
    "must be block or warn (got 'keep'). `keep` leaves failing data where readers find it, "
    "so it can only be set on a check: put `on_failure: keep` in that check's /* lakana */ block."
)


_PROPERTIES_REMOVED = (
    "is no longer a key of lakana.yaml: Lakana stored these strings and never used them. Remove "
    "the section; a note for people can be a `#` comment."
)


def _version_issue(raw: dict[Any, Any], *, text: str, path: str) -> ProjectIssue | None:
    """Refuse a format version this Lakana does not read.

    Parameters
    ----------
    raw
        The parsed document.
    text
        The file's text, for the line.
    path
        The file's path, for the issue.

    Returns
    -------
    ProjectIssue or None
        The refusal; `None` for the number 1 and for a file without the key.
    """
    if "version" not in raw:
        return None
    version = raw["version"]
    if type(version) is int and version == 1:
        return None
    if type(version) is int and version > 1:
        message = (
            f"version: this Lakana reads version 1 of the file's format, not {version}; update "
            "Lakana, or write the file for version 1 and `version: 1`."
        )
    else:
        message = "version: must be the number 1, without quotes: write `version: 1`."
    return ProjectIssue(path, key_line(text, ("version",)), message)


def _refuse_properties(raw: dict[Any, Any], *, text: str, path: str) -> list[ProjectIssue]:
    """Refuse a `properties:` section, with the reason, and take it out of the document.

    Parameters
    ----------
    raw
        The parsed document. A refused section is removed from it in place, so pydantic does not
        report it a second time.
    text
        The file's text, for the lines.
    path
        The file's path, for the issues.

    Returns
    -------
    list of ProjectIssue
        One per section, at the top level or under an environment.
    """
    places: list[tuple[tuple[str, ...], object]] = [((), raw)]
    environments = raw.get("environments")
    if isinstance(environments, dict):
        places += [(("environments", name), section) for name, section in environments.items()]
    issues: list[ProjectIssue] = []
    for where, section in places:
        if isinstance(section, dict) and "properties" in section:
            del section["properties"]
            parts = (*where, "properties")
            shown = ".".join(_loc_part(part) for part in parts)
            issues.append(
                ProjectIssue(path, key_line(text, parts), f"{shown}: {_PROPERTIES_REMOVED}")
            )
    return issues


def _refuse_keep_as_default(raw: dict[Any, Any], *, path: str) -> list[ProjectIssue]:
    """Refuse `keep` as the default of the checks, and take it out of the document.

    Pydantic would word this refusal its own way, so the document is checked first. It has
    whatever shape the YAML gave it: anything but a mapping is left to pydantic.

    Parameters
    ----------
    raw
        The parsed document. A refused ``checks.on_failure`` is removed from it in place, so
        pydantic does not report the same field a second time.
    path
        The file's path, for issues.

    Returns
    -------
    list of ProjectIssue
        One per place a ``checks.on_failure: keep`` stands.
    """
    places: list[tuple[str, object]] = [("checks", raw.get("checks"))]
    environments = raw.get("environments")
    if isinstance(environments, dict):
        for name, override in environments.items():
            if isinstance(override, dict):
                places.append((f"environments.{_loc_part(name)}.checks", override.get("checks")))
    issues: list[ProjectIssue] = []
    for where, section in places:
        if isinstance(section, dict) and section.get("on_failure") == "keep":
            del section["on_failure"]
            issues.append(ProjectIssue(path, None, f"{where}.on_failure: {_KEEP_AS_DEFAULT}"))
    return issues


def parse_project_config(
    text: str, *, limits: DeployLimits | None = None, path: str = "lakana.yaml"
) -> ProjectConfig:
    """Parse and validate a `lakana.yaml`.

    Parameters
    ----------
    text
        The file's content.
    limits
        Supplies the YAML size limit; the defaults when `None`.
    path
        The file's repository-relative path, for issues.

    Returns
    -------
    ProjectConfig
        The validated configuration.

    Raises
    ------
    ProjectValidationError
        With every problem found.
    """
    limits = limits or DeployLimits()
    try:
        raw = load_yaml(normalize_source(text), what=path, max_bytes=limits.yaml_bytes)
    except YamlError as exc:
        # A repeated key under a model's place is a model's name, or tells of one (#1049).
        model = _model_of(exc.path)
        issue = ProjectIssue(
            path,
            exc.line,
            str(exc),
            targets=() if model is None else (model,),
            withheld=None if model is None else "",
        )
        raise ProjectValidationError([issue]) from exc
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ProjectValidationError([ProjectIssue(path, 1, f"{path} must be a mapping.")])
    source = normalize_source(text)
    unread = _version_issue(raw, text=source, path=path)
    if unread is not None:
        # Alone: every other check would judge a format this Lakana does not know.
        raise ProjectValidationError([unread])
    issues = _refuse_keep_as_default(raw, path=path)
    issues += _refuse_properties(raw, text=source, path=path)
    issues += _unknown_job_issues(raw, text=source, path=path)
    issues += layer_config_issues(raw, text=source, path=path)
    try:
        config = ProjectConfig.model_validate(raw)
    except pydantic.ValidationError as exc:
        issues += pydantic_issues(exc, path=path, line=None, text=source)
    else:
        issues += _schedule_without_cron_issues(config, text=source, path=path)
        issues += _notify_without_webhook_issues(config, text=source, path=path)
        issues += translation_config_issues(config, text=source, path=path)
    if issues:
        raise ProjectValidationError(issues)
    return config
