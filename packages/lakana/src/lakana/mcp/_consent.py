"""Asking the person before a tool changes something, and answering a repeated call only once.

A program that runs agents may let a server ask the person a question. When it says so, each change
needs their answer, unless the server runs with ``--unattended``; otherwise ``--allow`` is their
consent. In a protected environment neither holds: a change there always needs a person's yes. The
question's words are fixed, and what an agent or a table wrote stands in it only as a quoted value.
"""

from __future__ import annotations

import logging
import re
import secrets
import time
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import anyio
from mcp.server import ServerRequestContext
from mcp_types import (
    CallToolResult,
    ClientCapabilities,
    ElicitationCapability,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    FormElicitationCapability,
    InputRequiredResult,
)

from lakana.mcp._tool import Question

logger = logging.getLogger("lakana.mcp")

_ANSWER_SECONDS = 300.0
"""How long a person has to answer."""

_MOST_QUESTIONS = 8
"""The most questions that are open at the same time."""

_KEPT_SECONDS = 600.0
"""How long the answer of a call that nobody waited for is kept for the next one like it."""

_LONGEST_VALUE = 200
"""The most characters of a value as a question shows it. A longer one is not cut: the call is
refused, since the person must see all of what they agree to."""

_MOST_VALUES = 20
"""The most values of one kind in a question, such as patterns of tables."""

MOST_TIMES = 2
"""How often a person is asked for one call: once more when what they agreed to has changed."""

_STRANGE = re.compile(r"[^A-Za-z0-9_.*?!\[\]-]")
"""What is not shown as it is in a question: spaces, line ends, markup, look-alike letters."""

_NO_FORM: dict[str, Any] = {"type": "object", "properties": {}}
"""The schema of the question's form: to agree is all there is to say."""

_ANSWER = "confirm"
"""The name of the one question of a call, for programs that send its answer with the next call."""

_STATELESS_SINCE = "2026-07-28"
"""From this version of the protocol on, a question is the answer of a call, not a request."""

_FORM = ClientCapabilities(elicitation=ElicitationCapability(form=FormElicitationCapability()))

_clock = time.monotonic


def _quoted(value: str) -> str:
    r"""Write a value so that it cannot be taken for a part of the question.

    Parameters
    ----------
    value
        The value, from anybody.

    Returns
    -------
    str
        It in quotes, on one line. Whatever an ordinary name does not have, a backslash too, stands
        as its number: ``\u0020`` for a space, with four digits, or ``\U0001f600`` with eight. So
        two values never look the same.
    """

    def number(found: re.Match[str]) -> str:
        code = ord(found[0])
        return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"

    return f'"{_STRANGE.sub(number, value)}"'


def words_of(name: str, question: Question) -> str | None:
    """Write the question.

    Parameters
    ----------
    name
        The tool's name.
    question
        What it is about.

    Returns
    -------
    str or None
        The text a person reads; `None` when it would be longer than they can be asked to read.
    """
    lines, kinds = [f"Tool: {name}"], Counter(label for label, _ in question.about)
    for label, value in question.about:
        shown = "" if value is None else _quoted(value)
        if len(shown) > _LONGEST_VALUE + 2 or kinds[label] > _MOST_VALUES:  # 2: the quotes
            return None
        lines.append(f"{label}: {shown}" if shown else label)
    about = "\n".join(lines)
    return (
        f"An AI agent wants to {question.does}.\n\n{about}\n\n"
        "Accept only if you want this. With any other answer nothing happens."
    )


@dataclass(frozen=True)
class Refusal:
    """Why a change does not happen.

    Parameters
    ----------
    code
        The stable code.
    detail
        What happened and what the agent should do.
    """

    code: str
    detail: str


_DECLINED = Refusal(
    "declined",
    "The person was asked and said no. Nothing was changed. Do not ask again or look for another "
    "way unless they want it.",
)
_NOT_CONFIRMED = Refusal(
    "not_confirmed",
    "The person was asked and did not agree: the question was closed or not answered in time, or "
    "the program could not ask it. Nothing was changed. Tell them what you wanted to do before "
    "you call the tool again.",
)
_CLOSED = Refusal(
    "question_closed",
    "The person's answer belongs to no open question: the question was already used, is older "
    "than five minutes, or was about another call. This call sent nothing, but it is not known "
    "whether an earlier call changed something. Before you call the tool again, look for a run or "
    "deploy that you do not know of, with list_runs or list_deploys.",
)
_TOO_LONG = Refusal(
    "question_too_long",
    f"The person must see all of what they agree to, and a question shows at most {_MOST_VALUES} "
    f"patterns, and at most {_LONGEST_VALUE} characters of each value (a character that ordinary "
    "names do not have takes 6 or 10). They were not asked, and nothing was changed. Use fewer or "
    "wider patterns, such as gold.*, or tell them what they would have to do themselves.",
)
NOBODY_TO_ASK = Refusal(
    "confirmation_needed",
    "The environment is protected. A change there always needs a person's yes, even when "
    "--allow-protected names the environment, and this program cannot ask for it. Nothing was "
    "changed. Do not look for another way yourself: tell the person you work for. They can use a "
    "program that asks them, let CI deploy, or cancel a run with `lakana runs cancel` or in the "
    "web interface.",
)
"""Why a change in a protected environment does not happen when no person can be asked."""

_TOO_MANY = Refusal(
    "too_many_calls",
    f"{_MOST_QUESTIONS} questions already wait for the person's answer. Nothing was changed. Call "
    "again when they have answered.",
)


def _verdict(answer: object) -> Refusal | None:
    """Read the person's answer.

    Parameters
    ----------
    answer
        What the program sent.

    Returns
    -------
    Refusal or None
        `None` only when they agreed.
    """
    if not isinstance(answer, ElicitResult):
        return _NOT_CONFIRMED
    return {"accept": None, "decline": _DECLINED}.get(answer.action, _NOT_CONFIRMED)


@dataclass(frozen=True)
class Asked:
    """A question that was the answer of a call.

    Parameters
    ----------
    call
        The tool and its arguments.
    question
        What the person was shown.
    times
        How often they were asked for this call, this question included.
    until
        Until when their answer counts.
    """

    call: str
    question: Question
    times: int
    until: float


class Consent:
    """The questions that are open."""

    def __init__(self) -> None:
        self._waiting = 0
        self._open: dict[str, Asked] = {}

    @staticmethod
    def can_ask(context: ServerRequestContext[Any]) -> bool:
        """Say whether the agent's program lets the person answer questions.

        Parameters
        ----------
        context
            The call's context.

        Returns
        -------
        bool
            Whether it declared so.
        """
        return context.session.check_client_capability(_FORM)

    async def ask(
        self,
        context: ServerRequestContext[Any],
        name: str,
        question: Question,
        times: int,
        call: str,
    ) -> InputRequiredResult | Refusal | None:
        """Ask the person, and wait for the answer where the protocol does.

        Parameters
        ----------
        context
            The call's context.
        name
            The tool's name.
        question
            The question.
        times
            How often the person is asked for this call, this question included.
        call
            The tool and its arguments: a later answer counts for these only.

        Returns
        -------
        InputRequiredResult, Refusal or None
            `None` when they agreed; a question to answer the call with, for a program that sends
            the call again with the person's answer.
        """
        words = words_of(name, question)
        if words is None:
            return _TOO_LONG
        form = ElicitRequestFormParams(message=words, requested_schema=_NO_FORM)
        if context.session.protocol_version >= _STATELESS_SINCE:
            now = _clock()
            self._open = {key: one for key, one in self._open.items() if one.until > now}
            while len(self._open) >= _MOST_QUESTIONS:  # programs do not say that they gave up
                del self._open[next(iter(self._open))]
            state = secrets.token_urlsafe(32)
            self._open[state] = Asked(call, question, times, now + _ANSWER_SECONDS)
            return InputRequiredResult(
                input_requests={_ANSWER: ElicitRequest(params=form)}, request_state=state
            )
        if self._waiting >= _MOST_QUESTIONS:
            return _TOO_MANY
        self._waiting += 1
        try:
            with anyio.move_on_after(_ANSWER_SECONDS):
                return _verdict(
                    await context.session.elicit_form(words, _NO_FORM, context.request_id)
                )
        except Exception as exc:  # whatever went wrong, nobody agreed
            logger.warning("The person could not be asked: %s", type(exc).__name__)
        finally:
            self._waiting -= 1
        return _NOT_CONFIRMED

    def redeem(
        self, state: str, answers: Mapping[str, object] | None, call: str
    ) -> Asked | Refusal:
        """Take the answer to a question that was the answer of an earlier call.

        Parameters
        ----------
        state
            What the question was sent with; it counts once.
        answers
            The answers the program sent.
        call
            The tool and its arguments now.

        Returns
        -------
        Asked or Refusal
            The question, when the person agreed to exactly this, in time.
        """
        asked = self._open.pop(state, None)
        if asked is None or asked.call != call or asked.until <= _clock():
            return _CLOSED
        return _verdict((answers or {}).get(_ANSWER)) or asked


@dataclass(eq=False)
class Attempt:
    """A call that changes something, from its start until its answer has been given.

    Parameters
    ----------
    result
        Its answer, once there is one.
    until
        Until when the answer is kept for the next call like it.
    began
        Whether its thread runs.
    """

    result: CallToolResult | None = None
    until: float = 0.0
    began: bool = False

    def end(self, result: CallToolResult, *, sent: bool) -> None:
        """Keep the answer for a while.

        Parameters
        ----------
        result
            The answer.
        sent
            Whether something may have been changed; otherwise the answer is not worth keeping.
        """
        self.until = _clock() + _KEPT_SECONDS if sent else 0.0
        self.result = result


class Attempts:
    """The changes under way, and those whose answer the agent did not wait for.

    An agent's program that gives up waiting cancels the call and may make it again, while the
    first one has already started a run. The second call then gets the first one's answer.
    """

    def __init__(self) -> None:
        self._known: dict[str, Attempt] = {}

    def under_way(self, call: str) -> bool:
        """Say whether the same call is being carried out.

        Parameters
        ----------
        call
            The tool and its arguments.

        Returns
        -------
        bool
            Whether it has begun and has no answer yet.
        """
        known = self._known.get(call)
        return known is not None and known.result is None

    def missed(self, call: str) -> CallToolResult | None:
        """Take the answer that the same call had and nobody waited for.

        Parameters
        ----------
        call
            The tool and its arguments.

        Returns
        -------
        CallToolResult or None
            The answer, once; `None` when there is none.
        """
        now = _clock()
        ended = [
            key for key, one in self._known.items() if one.result is not None and one.until <= now
        ]
        for key in ended:
            del self._known[key]
        known = self._known.get(call)
        if known is None or known.result is None:
            return None
        del self._known[call]
        return known.result

    def begin(self, call: str) -> Attempt:
        """Note that a call is being carried out.

        Parameters
        ----------
        call
            The tool and its arguments.

        Returns
        -------
        Attempt
            Where to put its answer.
        """
        self._known[call] = attempt = Attempt()
        return attempt

    def forget(self, call: str, attempt: Attempt) -> None:
        """Forget an attempt: its answer was given, or it did nothing.

        Parameters
        ----------
        call
            The tool and its arguments.
        attempt
            The attempt; a later one of the same call stays known.
        """
        if self._known.get(call) is attempt:
            del self._known[call]
