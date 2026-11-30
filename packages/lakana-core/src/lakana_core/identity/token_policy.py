"""How long a new personal or service-account token may live (#517, #393).

A personal access token issued without an expiry lives `DEFAULT_TOKEN_DAYS` (90 days), or the
instance's maximum when an administrator set a shorter one. An administrator chooses the maximum
lifetime of new tokens, separately for people and for service accounts, between
`TOKEN_MAX_DAYS_BOUNDS` (1 to 365 days, 90 by default), and may allow tokens that never expire
for the whole instance (`allow_no_expiry`, off by default). A request beyond the maximum, or for
no expiry while that is not allowed, is refused with a message that names the limit
(`token_expiry`).

The policy applies when a token is created; a token already issued keeps its expiry, and one
issued before the policy existed keeps working without one until it is revoked. The lists of
tokens mark every live token that the policy in force would not allow today
(`exceeds_policy`). The operator's bootstrap token is outside the policy: it never expires and
is never marked.

The settings live in `instance_settings` next to the session lengths, and change through
`lakana_core.identity.sessions.SessionService.set_limits`, audited as
`SIGN_IN_SETTINGS_CHANGED`. A change that widens the policy (`widens`) is accepted only from a
browser session with a fresh passkey touch, never from a token (`WIDEN_FROM_BROWSER`).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from lakana_core.errors import ValidationError
from lakana_core.models import InstanceSetting, PersonalAccessToken, PrincipalType

DEFAULT_TOKEN_DAYS = 90
"""How long a new token lives when its request names no expiry, unless the maximum is shorter."""

TOKEN_MAX_DAYS_BOUNDS = (1, 365)
"""The shortest and the longest maximum lifetime an administrator may choose, in days."""

EXPIRY_NOTICE = timedelta(days=7)
"""How long before its expiry a token is announced to its owner (whoami, the web interface)."""

PERSON_MAX_KEY = "tokens.person_max_days"  # nosec B105 -- a setting name, not a secret
"""The instance setting that holds the maximum lifetime of a person's new tokens, in days."""

SERVICE_ACCOUNT_MAX_KEY = "tokens.service_account_max_days"  # nosec B105 -- a setting name
"""The instance setting that holds the maximum lifetime of a service account's new tokens."""

NO_EXPIRY_KEY = "tokens.allow_no_expiry"  # nosec B105 -- a setting name, not a secret
"""The instance setting that says whether a new token may never expire."""

POLICY_KEYS = (PERSON_MAX_KEY, SERVICE_ACCOUNT_MAX_KEY, NO_EXPIRY_KEY)
"""Every key of the token policy."""

WIDEN_FROM_BROWSER = (
    "Only the web interface can widen the token policy (a longer maximum, or allowing tokens "  # nosec B105 -- a refusal message, not a credential
    "that never expire), after a passkey touch: change it under Settings → Sign-in, API "
    "tokens. With a token you may only shorten a maximum or stop allowing tokens without expiry."
)
"""The refusal of a token credential that tries to widen the token policy (maintainer, #517)."""


@dataclass(frozen=True)
class TokenPolicy:
    """The lifetime rules for new personal access tokens.

    Parameters
    ----------
    person_max_days
        The longest a person's new token may live, in days.
    service_account_max_days
        The longest a service account's new token may live, in days.
    allow_no_expiry
        Whether a new token may be issued without an expiry, when its request asks for that.
    """

    person_max_days: int = DEFAULT_TOKEN_DAYS
    service_account_max_days: int = DEFAULT_TOKEN_DAYS
    allow_no_expiry: bool = False

    def max_days(self, kind: PrincipalType) -> int:
        """Say how long a new token of this kind of principal may live.

        Parameters
        ----------
        kind
            The type of the principal the token signs in as.

        Returns
        -------
        int
            The maximum, in days.
        """
        if kind is PrincipalType.SERVICE_ACCOUNT:
            return self.service_account_max_days
        return self.person_max_days

    def default_days(self, kind: PrincipalType) -> int:
        """Say how long a new token lives when its request names no expiry.

        Parameters
        ----------
        kind
            The type of the principal the token signs in as.

        Returns
        -------
        int
            `DEFAULT_TOKEN_DAYS`, or the maximum when it is shorter.
        """
        return min(DEFAULT_TOKEN_DAYS, self.max_days(kind))


TOKEN_POLICY_DEFAULTS = TokenPolicy()
"""The policy of an instance whose administrator changed nothing: 90 days, no token without
expiry."""


def _whole_number(value: object) -> int | None:
    """Read a stored whole number, never a flag (JSON's `true` is an `int` in Python).

    Parameters
    ----------
    value
        The stored value.

    Returns
    -------
    int or None
        The number; `None` for anything else.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def read_token_policy(session: Session) -> TokenPolicy:
    """Read the token policy in force.

    Parameters
    ----------
    session
        Database session.

    Returns
    -------
    TokenPolicy
        The stored values; `TOKEN_POLICY_DEFAULTS`' for each one never set.
    """
    stored = dict(
        session.execute(
            select(InstanceSetting.key, InstanceSetting.value).where(
                InstanceSetting.key.in_(POLICY_KEYS)
            )
        ).all()
    )
    person = _whole_number(stored.get(PERSON_MAX_KEY))
    service = _whole_number(stored.get(SERVICE_ACCOUNT_MAX_KEY))
    never = stored.get(NO_EXPIRY_KEY)
    defaults = TOKEN_POLICY_DEFAULTS
    return TokenPolicy(
        person_max_days=person if person is not None else defaults.person_max_days,
        service_account_max_days=(
            service if service is not None else defaults.service_account_max_days
        ),
        allow_no_expiry=never if isinstance(never, bool) else defaults.allow_no_expiry,
    )


def widens(before: TokenPolicy, after: TokenPolicy) -> bool:
    """Say whether a change lets new tokens live longer than before.

    Parameters
    ----------
    before
        The policy in force.
    after
        The policy asked for.

    Returns
    -------
    bool
        `True` when either maximum grows, or tokens without expiry become allowed.
    """
    return (
        after.person_max_days > before.person_max_days
        or after.service_account_max_days > before.service_account_max_days
        or (after.allow_no_expiry and not before.allow_no_expiry)
    )


def check_token_policy(policy: TokenPolicy) -> None:
    """Refuse a maximum lifetime outside `TOKEN_MAX_DAYS_BOUNDS`, naming the bound.

    Parameters
    ----------
    policy
        The policy to store.

    Raises
    ------
    ValidationError
        When either maximum is below 1 day or above 365 days.
    """
    low, high = TOKEN_MAX_DAYS_BOUNDS
    for what, days in (
        ("people's", policy.person_max_days),
        ("service accounts'", policy.service_account_max_days),
    ):
        if days < low:
            raise ValidationError(
                f"The maximum lifetime of {what} tokens is at least {low} day (got {days})."
            )
        if days > high:
            raise ValidationError(
                f"The maximum lifetime of {what} tokens is at most {high} days (got {days}), so "
                "that a token copied into a script stops working within a year. To let a token "
                "never expire, allow tokens without expiry instead."
            )


def _who(kind: PrincipalType) -> str:
    """Name the kind of owner a limit is for, as the refusals say it.

    Parameters
    ----------
    kind
        The type of the principal.

    Returns
    -------
    str
        ``people`` or ``service accounts``.
    """
    return "service accounts" if kind is PrincipalType.SERVICE_ACCOUNT else "people"


def token_expiry(
    policy: TokenPolicy,
    kind: PrincipalType,
    *,
    now: datetime,
    expires_at: datetime | None,
    no_expiry: bool,
    expires_in_days: int | None = None,
) -> datetime | None:
    """Work out a new token's expiry under the policy, or refuse it naming the limit.

    Parameters
    ----------
    policy
        The policy in force.
    kind
        The type of the principal the token signs in as.
    now
        The time of issue.
    expires_at
        The expiry asked for; `None` for the default.
    no_expiry
        Whether the request asks for a token that never expires.
    expires_in_days
        The expiry asked for as a number of days from `now`, instead of `expires_at`; judged
        against the maximum before any date is worked out, so any number gets the message
        that names the limit.

    Returns
    -------
    datetime or None
        The expiry to store; `None` only for an allowed request without expiry.

    Raises
    ------
    ValidationError
        When both an expiry and no expiry are asked for (or both forms of expiry); when no
        expiry is asked for and the instance does not allow it; when the expiry is not in the
        future; or when it lies past the maximum for this kind of owner. Each message names the
        limit and how to change it.
    """
    longest = policy.max_days(kind)
    if expires_in_days is not None:
        if expires_at is not None:
            raise ValidationError("Ask for an expiry as a date or as a number of days, not both.")
        if expires_in_days < 1:
            raise ValidationError(
                f"A token works at least 1 day (asked for {expires_in_days} days)."
            )
        _refuse_past_maximum(longest, kind, expires_in_days)
        if no_expiry:
            raise ValidationError("Ask for an expiry or for a token that never expires, not both.")
        return now + timedelta(days=expires_in_days)
    if no_expiry:
        if expires_at is not None:
            raise ValidationError("Ask for an expiry or for a token that never expires, not both.")
        if not policy.allow_no_expiry:
            raise ValidationError(
                "This instance does not allow tokens that never expire. Choose an expiry of at "
                f"most {longest} days, the maximum for {_who(kind)}; an administrator may allow "
                "tokens without expiry in the web interface, under Settings → Sign-in, API tokens."
            )
        return None
    if expires_at is None:
        return now + timedelta(days=policy.default_days(kind))
    if expires_at <= now:
        raise ValidationError(
            f"A token's expiry must lie in the future (asked for {expires_at.isoformat()})."
        )
    _refuse_past_maximum(longest, kind, math.ceil((expires_at - now) / timedelta(days=1)))
    return expires_at


def _refuse_past_maximum(longest: int, kind: PrincipalType, asked: int) -> None:
    """Refuse an expiry longer than the maximum, naming it and how to change it.

    Parameters
    ----------
    longest
        The maximum for this kind of owner, in days.
    kind
        The type of the principal the token signs in as.
    asked
        The days asked for, a part of a day counting as a whole one.

    Raises
    ------
    ValidationError
        When `asked` is above `longest`.
    """
    if asked > longest:
        raise ValidationError(
            f"Tokens of {_who(kind)} may live at most {longest} days on this instance (asked "
            f"for {asked} days). Choose {longest} days or fewer, or ask an administrator to "
            "raise the maximum (up to 365 days) in the web interface, under Settings → Sign-in, "
            "API tokens."
        )


def exceeds_policy(
    policy: TokenPolicy, kind: PrincipalType, token: PersonalAccessToken, *, now: datetime
) -> bool:
    """Say whether a live token lives longer than the policy in force would allow a new one.

    Parameters
    ----------
    policy
        The policy in force.
    kind
        The type of the token's owner.
    token
        The token.
    now
        The time to judge at: a token that has ended is never marked.

    Returns
    -------
    bool
        `True` for a token without expiry while the instance does not allow one, or one whose
        lifetime from its creation is longer than the maximum; `False` for the operator's
        bootstrap token, which the policy leaves out, and for a revoked or expired token.
    """
    if token.bootstrap or token.revoked_at is not None:
        return False
    if token.expires_at is not None and token.expires_at <= now:
        return False
    if token.expires_at is None:
        return not policy.allow_no_expiry
    return token.expires_at - token.created_at > timedelta(days=policy.max_days(kind))
