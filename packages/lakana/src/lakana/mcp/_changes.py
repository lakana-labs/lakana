"""The tools that change something: dry runs, runs and deploys, each behind ``--allow``.

They ask the public SDK, as every tool does, so Lakana authorizes and audits them. What this module
adds are limits of its own: a protected environment is refused unless the person who started the
server named it, and a change whose outcome is not known is never reported as failed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from typing import Annotated, TypeVar

import httpx
from pydantic import Field

from lakana._models import Deploy, DeployAccepted, Environment, JobStart, Run
from lakana.errors import (
    Conflict,
    InvalidResponse,
    LakanaConnectionError,
    LakanaError,
    PermissionDenied,
    RequestTimeout,
    ValidationError,
)
from lakana.mcp._answers import Json, Shown, document_answer, plain, shown
from lakana.mcp._operations import DEPLOY_FIELDS, DEPLOY_NOTES
from lakana.mcp._tool import Arguments, Call, EnvironmentName, Question, Tool, question_of

DRY_RUNS, RUNS, DEPLOYS = "dry-runs", "runs", "deploys"
"""The values of ``--allow``."""

_MOST_SECONDS = 30.0
"""How long a dry run is waited for."""

_FIRST_PAUSE, _LONGEST_PAUSE = 0.25, 2.0
"""The seconds between two looks at a dry run: the first, and the most."""

_RECENT = 50
"""How many of the newest deploys are searched for one that has not ended."""

_clock = time.monotonic

_Answered = TypeVar("_Answered")

_Repository = Annotated[
    str, Field(min_length=1, description="The repository's name in Lakana; list_deploys shows it")
]
_RunId = Annotated[str, Field(min_length=1, description="The run's id; list_runs has it")]
_Pattern = Annotated[str, Field(min_length=1, max_length=255)]
_COMMIT = r"^[0-9a-fA-F]{40}$"


class DeployCommit(Arguments):
    """The arguments of ``dry_run_deploy`` and ``deploy``."""

    environment: EnvironmentName
    repository: _Repository
    commit: Annotated[
        str,
        Field(
            pattern=_COMMIT,
            description="The full id of the commit, 40 hexadecimal digits, not a branch or tag; "
            "it must be on a branch or tag of the registered repository, so push it first",
        ),
    ]


class Rollback(Arguments):
    """The arguments of ``rollback``."""

    environment: EnvironmentName
    repository: _Repository
    commit: Annotated[
        str,
        Field(
            pattern=_COMMIT,
            description="The full id of the commit to go back to, 40 hexadecimal digits; it was "
            "deployed to this environment before: list_deploys shows it as resolved_sha",
        ),
    ]


class StartRun(Arguments):
    """The arguments of ``start_run``."""

    environment: EnvironmentName
    repository: _Repository
    job: Annotated[
        str | None,
        Field(min_length=1, description="Start this job of the project; not together with select"),
    ] = None
    select: Annotated[
        tuple[_Pattern, ...],
        Field(
            max_length=100,
            description="Build only the tables whose dotted names match one of these patterns, "
            "such as gold.*; without it and job, every table of the project",
        ),
    ] = ()
    upstream: Annotated[
        bool, Field(description="With select: also build everything those tables are built from")
    ] = False
    downstream: Annotated[
        bool, Field(description="With select: also build everything that is built from them")
    ] = False


class OneRun(Arguments):
    """The arguments of ``cancel_run`` and ``resume_run``."""

    environment: EnvironmentName
    run_id: _RunId


class OutcomeUnknown(LakanaError):
    """Whether a change happened is not known: it was sent, and no answer says what became of it.

    Parameters
    ----------
    how_to_look
        Where the agent sees what became of it.
    status
        The HTTP status of the answer, if there was one.
    """

    def __init__(self, how_to_look: str, status: int | None = None) -> None:
        super().__init__(
            "The request was sent to Lakana, but its answer did not arrive or could not be used: "
            f"it may have been carried out. Do not call the tool again before you have looked. "
            f"{how_to_look}",
            code="outcome_unknown",
            status=status,
        )


def _is_refusal(exc: LakanaError) -> bool:
    """Say whether an error proves that nothing was changed.

    Parameters
    ----------
    exc
        The SDK's error.

    Returns
    -------
    bool
        `True` for a refusal, for a request the SDK did not send and for a connection that was
        never made; `False` for a broken connection, an answer that cannot be read and an error
        of the server or of something in between, which may come after the change.
    """
    if isinstance(exc, LakanaConnectionError):
        never_sent = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
        return isinstance(exc.__cause__, never_sent)
    if isinstance(exc, (InvalidResponse, RequestTimeout)):
        return False
    return exc.status is None or 400 <= exc.status < 500


def _send(call: Call, how_to_look: str, send: Callable[[], _Answered]) -> _Answered:
    """Send the one request of a tool that changes something, exactly once.

    Parameters
    ----------
    call
        Who asks.
    how_to_look
        Where to see what became of it when the answer is lost.
    send
        Sends it.

    Returns
    -------
    object
        What the SDK answers.

    Raises
    ------
    LakanaError
        If nothing was sent, or Lakana refused.
    OutcomeUnknown
        If it may have been carried out.
    """
    if call.left.is_set():
        raise LakanaError("The call was cancelled. Nothing was sent.", code="cancelled")
    since = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    call.sent = f"{how_to_look} It was sent at {since}, by the clock of the machine of this server."
    try:
        return send()
    except LakanaError as exc:
        if _is_refusal(exc):
            call.sent = None
            raise
        raise OutcomeUnknown(call.sent, exc.status) from exc
    except Exception as exc:  # an answer the SDK cannot read, such as another server's page
        raise OutcomeUnknown(call.sent) from exc


def _environment(call: Call, name: str) -> Environment:
    """Read an environment now, and refuse one that is protected and was not named.

    Parameters
    ----------
    call
        Who asks.
    name
        The environment.

    Returns
    -------
    Environment
        The environment as Lakana has it.

    Raises
    ------
    PermissionDenied
        If it is protected and ``--allow-protected`` does not name it.
    InvalidResponse
        If Lakana answers with another one, or does not say whether it is protected.
    LakanaError
        If it cannot be read: then it is not known to be unprotected either.
    """
    found = call.client.environments.get(name)
    if found.name != name or not isinstance(found.is_protected, bool):
        raise InvalidResponse(
            "Lakana did not say whether the environment is protected. Nothing was changed."
        )
    if found.is_protected and name not in call.protected:
        raise PermissionDenied(
            f"The environment {name} is protected, and this MCP server was started without "
            f"--allow-protected {name}. Nothing was changed. Do not look for another way: tell "
            "the person you work for.",
            code="environment_protected",
        )
    return found


def _place(found: Environment) -> tuple[str, str]:
    """Name an environment in a question.

    Parameters
    ----------
    found
        The environment.

    Returns
    -------
    tuple of str
        What it is called there, and its name.
    """
    return ("Protected environment" if found.is_protected else "Environment", found.name)


def _as_agreed(call: Call, question: Question) -> None:
    """Refuse a change that needs a person's yes and does not have it for what it is now.

    This is the last look before the change is sent, with what Lakana said just now, and the one
    place that decides: in a protected environment nothing is changed without a yes to just this
    question, whatever the options say and whether or not the agent's program can ask. Elsewhere
    ``--allow`` is the consent, unless somebody was asked: then their yes is only for what they saw.

    Parameters
    ----------
    call
        Who asks.
    question
        What the question says now.

    Raises
    ------
    LakanaError
        If they agreed to something else, or were not asked and must be; `Call.changed` then
        holds what to ask them.
    """
    if (question.protected or call.agreed is not None) and question != call.agreed:
        call.changed = question
        raise LakanaError(
            "What the person agreed to was no longer as it was shown to them, such as the "
            "protection of the environment. Nothing was changed. Tell them before you call the "
            "tool again.",
            code="changed_meanwhile",
        )


def _selects_all(pattern: str) -> bool:
    """Say whether a pattern of nothing but wildcards matches every table's name.

    Parameters
    ----------
    pattern
        The pattern, as `fnmatch` reads it.

    Returns
    -------
    bool
        For example `True` for ``*`` and ``*.*``, `False` for ``*.?``.
    """
    names = ("a.b", "aa.bb", "aa.bb.cc")
    return not pattern.strip("*?.") and all(fnmatchcase(name, pattern) for name in names)


def _not_twice(call: Call, asked: DeployCommit | Rollback, kind: str) -> None:
    """Refuse a deploy or rollback that is already on its way.

    Lakana queues a second one behind the first, which a retry would start unnoticed.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    kind
        ``deploy`` or ``rollback``.

    Raises
    ------
    Conflict
        If the same one has not ended.
    """
    page = call.client.deploys.list(asked.environment, repository=asked.repository, limit=_RECENT)
    for item in page.items:
        same = item.kind == kind and item.requested_ref == asked.commit.lower()
        if same and item.status in {"queued", "running"}:
            raise Conflict(
                f"The same {kind} is already {item.status}, with the id {item.id}. Nothing was "
                "started. Follow it with get_deploy.",
                code="already_running",
            )


def _job_not_twice(call: Call, asked: StartRun) -> None:
    """Refuse to start a job that already runs, or what cannot be started.

    Lakana lets a second start of a job wait for the first run and then starts it, which a retry
    would do unnoticed. A second run without a job is refused by Lakana itself.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.

    Raises
    ------
    ValidationError
        For a job together with a selection.
    Conflict
        If a run of the job has not ended.
    """
    if asked.job is None:
        return
    if asked.select or asked.upstream or asked.downstream:
        raise ValidationError(
            "job: a job has its own selection; leave out select, upstream and downstream, or job.",
            code="invalid_arguments",
        )
    page = call.client.runs.list(
        asked.environment,
        repository=asked.repository,
        job=asked.job,
        status="queued,running",
        limit=1,
    )
    if page.items:
        run = page.items[0]
        raise Conflict(
            f"The job already has a run that is {run.status}, with the id {run.id}. Nothing was "
            "started. Follow it with get_run.",
            code="already_running",
        )


def _dry_run(call: Call, asked: DeployCommit, fields: Shown) -> Json:
    """Run ``dry_run_deploy``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The dry run, ended or not.

    Raises
    ------
    LakanaError
        If it was refused, or accepted and then could not be read.
    """
    deadline = _clock() + _MOST_SECONDS
    _environment(call, asked.environment)
    accepted = _send(
        call,
        "Call list_deploys and look for the newest dry_run of this commit; another one does no "
        "harm.",
        lambda: call.client.deploys.create(
            asked.environment, asked.repository, kind="dry_run", ref=asked.commit
        ),
    )
    pause = _FIRST_PAUSE
    while True:
        try:
            found = call.client.deploys.get(asked.environment, accepted.id)
        except LakanaError as exc:
            raise LakanaError(
                f"The dry run was accepted with the id {accepted.id}, but it could not be read "
                "just now. Call get_deploy with this id in a moment.",
                code="not_read_yet",
                status=exc.status,
            ) from exc
        left = deadline - _clock()
        ended = found.status not in {"queued", "running"}
        if ended or left <= 0 or call.left.is_set():
            break
        with call.resting():
            call.left.wait(min(pause, left))
        pause = min(pause * 2, _LONGEST_PAUSE)
    answer = document_answer(
        plain(found, fields), [], question=question_of("dry_run_deploy", asked), cursor=None
    )
    if not ended:
        said = "The dry run has not ended yet. Call get_deploy with its id for what it finds."
        answer["note"] = f"{said} {answer['note']}" if answer["note"] else said
    return answer


def _deploy_question(call: Call, asked: DeployCommit) -> Question:
    """Check a call of ``deploy`` and say what to ask.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.

    Returns
    -------
    Question
        The question.
    """
    found = _environment(call, asked.environment)
    _not_twice(call, asked, "deploy")
    return Question(
        "deploy a commit. From then on the environment builds its tables from it, and jobs that "
        "start on a deploy start now",
        (_place(found), ("Repository", asked.repository), ("Commit", asked.commit)),
        found.is_protected,
    )


def _rollback_question(call: Call, asked: Rollback) -> Question:
    """Check a call of ``rollback`` and say what to ask.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.

    Returns
    -------
    Question
        The question.
    """
    found = _environment(call, asked.environment)
    _not_twice(call, asked, "rollback")
    return Question(
        "go back to a commit that was deployed before. From then on the environment builds its "
        "tables from it again",
        (_place(found), ("Repository", asked.repository), ("Commit", asked.commit)),
        found.is_protected,
    )


def _start_question(call: Call, asked: StartRun) -> Question:
    """Check a call of ``start_run`` and say what to ask.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.

    Returns
    -------
    Question
        The question.
    """
    found = _environment(call, asked.environment)
    _job_not_twice(call, asked)
    what: list[tuple[str, str | None]] = []
    if asked.job is not None:
        what.append(("Job", asked.job))
    else:
        if not asked.select or any(map(_selects_all, asked.select)):
            what.append(("Every table of the project", None))
        what += [("Tables", pattern) for pattern in asked.select]
        if asked.upstream:
            what.append(("And everything these tables are built from", None))
        if asked.downstream:
            what.append(("And everything that is built from these tables", None))
    return Question(
        "start a run. It builds tables again and replaces what they hold",
        (_place(found), ("Repository", asked.repository), *what),
        found.is_protected,
    )


def _question_about_run(call: Call, asked: OneRun, does: str) -> Question:
    """Ask about the run a call names, as Lakana has it.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    does
        What happens to it.

    Returns
    -------
    Question
        The question, with its environment, repository, job and id.
    """
    found = _environment(call, asked.environment)
    run = call.client.runs.get(asked.environment, asked.run_id)
    job = () if run.job is None else (("Job", run.job),)
    about = (_place(found), ("Repository", run.repository), *job, ("Run", run.id))
    return Question(does, about, found.is_protected)


def _cancel_question(call: Call, asked: OneRun) -> Question:
    """Check a call of ``cancel_run`` and say what to ask.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.

    Returns
    -------
    Question
        The question.
    """
    return _question_about_run(
        call, asked, "cancel a run. Tables it has not built yet stay as they are"
    )


def _resume_question(call: Call, asked: OneRun) -> Question:
    """Check a call of ``resume_run`` and say what to ask.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.

    Returns
    -------
    Question
        The question.
    """
    return _question_about_run(
        call,
        asked,
        "start a run that builds what another run did not: its tasks that failed, were cancelled "
        "or waited for them",
    )


_LOOK_AT_RUNS = "Call list_runs for this environment: is there a run that was created since?"
_LOOK_AT_DEPLOYS = "Call list_deploys for this environment: is there one that was created since?"


def _deploy(call: Call, asked: DeployCommit, fields: Shown) -> Json:
    """Run ``deploy``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The queued deploy.
    """
    _as_agreed(call, _deploy_question(call, asked))
    accepted = _send(
        call,
        _LOOK_AT_DEPLOYS,
        lambda: call.client.deploys.create(asked.environment, asked.repository, ref=asked.commit),
    )
    return _started(accepted, fields, "get_deploy")


def _rollback(call: Call, asked: Rollback, fields: Shown) -> Json:
    """Run ``rollback``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The queued rollback.
    """
    _as_agreed(call, _rollback_question(call, asked))
    accepted = _send(
        call,
        _LOOK_AT_DEPLOYS,
        lambda: call.client.deploys.create(
            asked.environment, asked.repository, kind="rollback", to_sha=asked.commit
        ),
    )
    return _started(accepted, fields, "get_deploy")


def _start_run(call: Call, asked: StartRun, fields: Shown) -> Json:
    """Run ``start_run``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The queued run, or the run that the start of a job waits for.
    """
    _as_agreed(call, _start_question(call, asked))
    job = asked.job

    def start() -> JobStart:
        if job is not None:
            return call.client.jobs.start(asked.environment, asked.repository, job)
        run = call.client.runs.start(
            asked.environment,
            asked.repository,
            select=asked.select,
            upstream=asked.upstream,
            downstream=asked.downstream,
        )
        return JobStart(run=run, waiting=None)

    started = _send(call, _LOOK_AT_RUNS, start)
    answer = _started(started, fields, "get_run")
    if started.run is None:
        answer["note"] = (
            "No run was started yet: another run of the project has not ended, and this one "
            "starts after it. Do not start it again; list_runs shows it once it has started."
        )
    return answer


def _cancel_run(call: Call, asked: OneRun, fields: Shown) -> Json:
    """Run ``cancel_run``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The run.
    """
    _as_agreed(call, _cancel_question(call, asked))
    run = _send(
        call,
        "Call get_run with this run_id: cancel_requested says whether it arrived.",
        lambda: call.client.runs.cancel(asked.environment, asked.run_id),
    )
    return _started(run, fields, "get_run")


def _resume_run(call: Call, asked: OneRun, fields: Shown) -> Json:
    """Run ``resume_run``.

    Parameters
    ----------
    call
        Who asks.
    asked
        The arguments.
    fields
        The fields to show.

    Returns
    -------
    dict
        The new run.
    """
    _as_agreed(call, _resume_question(call, asked))
    run = _send(
        call, _LOOK_AT_RUNS, lambda: call.client.runs.resume(asked.environment, asked.run_id)
    )
    return _started(run, fields, "get_run")


def _started(what: DeployAccepted | JobStart | Run, fields: Shown, follow: str) -> Json:
    """Answer with what was started, without waiting for it.

    Parameters
    ----------
    what
        What the SDK answered.
    fields
        The fields to show.
    follow
        The tool that shows how it goes on.

    Returns
    -------
    dict
        The answer.
    """
    note = f"It has not ended: {follow} with the id shows how it goes on."
    return {**plain(what, fields), "next_cursor": None, "truncated": False, "note": note}


_ENDINGS = {
    "next_cursor": "Always null.",
    "truncated": "Always false.",
    "note": "What to do next.",
}
"""What the fields at the end of an answer say for the tools that start something."""

_RUN_FIELDS = shown("id", "repository", "job", "status", "cancel_requested", "commit_sha")

CHANGE_TOOLS: tuple[Tool, ...] = (
    Tool(
        name="dry_run_deploy",
        title="Try out a deploy",
        description="Check a commit against an environment without deploying it: which tables "
        "and jobs a deploy would add, change or remove, its warnings, and why it would fail. It "
        "changes nothing. Waits up to 30 seconds; a dry run that takes longer goes on, and "
        "get_deploy shows what it finds. Do this before you ask for a deploy.",
        arguments=DeployCommit,
        answer=Deploy,
        listed=False,
        fields=DEPLOY_FIELDS,
        run=_dry_run,
        notes=DEPLOY_NOTES
        | {"note": "What is missing and how to get it, also while the dry run goes on."},
        waits=True,
        allow=(DRY_RUNS, DEPLOYS),
    ),
    Tool(
        name="start_run",
        title="Start a run",
        description="Build tables again: the whole project of a repository, one of its jobs, or "
        "the tables that match select. Only when the person you work for asked for it. Answers "
        "at once with the run's id; get_run shows how it goes on. A project has one run at a "
        "time.",
        arguments=StartRun,
        answer=JobStart,
        listed=False,
        fields=shown(
            *(f"run.{name}" for name in ("id", "repository", "job", "status", "commit_sha")),
            "waiting.job",
            "waiting.waits_for_run_id",
        ),
        run=_start_run,
        read_only=False,
        destructive=True,
        allow=(RUNS,),
        question=_start_question,
        notes=_ENDINGS
        | {
            "run": "The run that was started; null when it waits for another one.",
            "waiting": "The start of a job that waits for a run of the project to end; else null.",
        },
    ),
    Tool(
        name="cancel_run",
        title="Cancel a run",
        description="Stop a run that has not ended. Only when the person you work for asked for "
        "it. Tables it already built keep what was built. Answers at once; get_run shows when "
        "the run has stopped.",
        arguments=OneRun,
        answer=Run,
        listed=False,
        fields=_RUN_FIELDS,
        run=_cancel_run,
        read_only=False,
        destructive=True,
        idempotent=True,
        allow=(RUNS,),
        question=_cancel_question,
        notes=_ENDINGS,
    ),
    Tool(
        name="resume_run",
        title="Resume a run",
        description="Start a new run for the tasks of a finished run that failed, were cancelled "
        "or waited for one that did. Look at the cause with get_run first: without a change it "
        "fails again. Only when the person you work for asked for it. Answers at once with the "
        "new run's id; get_run shows how it goes on.",
        arguments=OneRun,
        answer=Run,
        listed=False,
        fields=_RUN_FIELDS,
        run=_resume_run,
        read_only=False,
        destructive=True,
        allow=(RUNS,),
        question=_resume_question,
        notes=_ENDINGS | {"id": "The id of the new run."},
    ),
    Tool(
        name="deploy",
        title="Deploy a commit",
        description="Make a commit of a registered repository the one an environment builds its "
        "tables from. Only when the person you work for asked for this deploy; try it with "
        "dry_run_deploy first and tell them what it found. Jobs that start on a deploy start "
        "with it. Answers at once with the deploy's id; get_deploy shows how it ends.",
        arguments=DeployCommit,
        answer=DeployAccepted,
        listed=False,
        fields=shown("id", "status"),
        run=_deploy,
        read_only=False,
        destructive=True,
        allow=(DEPLOYS,),
        question=_deploy_question,
        notes=_ENDINGS | {"id": "The deploy's id, which get_deploy takes."},
    ),
    Tool(
        name="rollback",
        title="Roll back to a commit",
        description="Go back to a commit that was deployed to the environment before. It changes "
        "what is built from then on, not what the tables hold now. Only when the person you work "
        "for asked for it. Answers at once with the rollback's id; get_deploy shows how it ends.",
        arguments=Rollback,
        answer=DeployAccepted,
        listed=False,
        fields=shown("id", "status"),
        run=_rollback,
        read_only=False,
        destructive=True,
        allow=(DEPLOYS,),
        question=_rollback_question,
        notes=_ENDINGS | {"id": "The rollback's id, which get_deploy takes."},
    ),
)
"""The tools that need ``--allow``.

``deploys`` also offers the dry run: whoever may deploy a commit may see first what it would do, and
an agent without it would deploy unseen.
"""
