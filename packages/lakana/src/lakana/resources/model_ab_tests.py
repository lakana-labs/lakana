"""A model's A/B tests: the tests, every change, and the group sizes of each scoring run.

A project starts, widens and ends a test of a model it trains in its ``lakana.yaml``
(``environments.<env>.models.ab_tests``), and each deploy that changes one is recorded. Here they
are read, by anyone who may read the model. Group sizes are shown only for the prediction tables
you may read; the others are counted in `hidden_tables`, never named.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from lakana._http import HttpTransport, every_page, query_params
from lakana._models import (
    AbTest,
    AbTestArmSize,
    AbTestHistoryEntry,
    AbTestHistoryPage,
    AbTestPage,
    AbTestRun,
    AbTestRunPage,
    AbTestSizes,
)
from lakana._routes import ROUTES
from lakana.errors import InvalidResponse
from lakana.resources._model_json import _maybe_text, _number, _page, _text
from lakana.resources.artifacts import Artifacts, _object

_ODD = "The server's answer is not {what} as a Lakana server sends it."


def _arms(value: object) -> dict[str, int]:
    """Check the arms of a test the server sent.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    dict
        Pointer → share in basis points.

    Raises
    ------
    TypeError
        If it is not a map of names to whole numbers.
    """
    if not isinstance(value, dict):
        raise TypeError(value)
    return {_text(pointer): _number(share) for pointer, share in value.items()}


def _maybe_arms(value: object) -> dict[str, int] | None:
    """Check arms the server sent, or their absence.

    Parameters
    ----------
    value
        The decoded value.

    Returns
    -------
    dict or None
        `value`.
    """
    return None if value is None else _arms(value)


def _sizes(data: Any) -> AbTestSizes:  # ruff: ignore[any-type]
    """Build the sizes of one run.

    Parameters
    ----------
    data
        The decoded `AbTestSizesOut`.

    Returns
    -------
    AbTestSizes
        The sizes.
    """
    return AbTestSizes(
        run_id=_maybe_text(data.get("run_id")),
        recorded_at=_text(data["recorded_at"]),
        arms=[
            AbTestArmSize(
                arm=_text(arm["arm"]),
                table=_text(arm["table"]),
                entities=_number(arm["entities"]),
                rows=_number(arm["rows"]),
            )
            for arm in data["arms"]
        ],
    )


def ab_test_from_json(data: object) -> AbTest:
    """Build an `AbTest` from the platform API's JSON body.

    Parameters
    ----------
    data
        The decoded `AbTestOut` body.

    Returns
    -------
    AbTest
        The test; a `status` this release does not know is kept as it came.

    Raises
    ------
    InvalidResponse
        If a field a test always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        sizes = data.get("sizes")
        return AbTest(
            name=_text(data["name"]),
            status=_text(data["status"]),
            arms=_arms(data["arms"]),
            started_at=_text(data["started_at"]),
            started_commit=_text(data["started_commit"]),
            started_by=_maybe_text(data.get("started_by")),
            ended_at=_maybe_text(data.get("ended_at")),
            sizes=None if sizes is None else _sizes(sizes),
            hidden_tables=_number(data.get("hidden_tables", 0)),
        )
    except (AssertionError, AttributeError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a model's A/B test")) from None


def ab_test_change_from_json(data: object) -> AbTestHistoryEntry:
    """Build an `AbTestHistoryEntry` from the platform API's JSON body.

    Parameters
    ----------
    data
        The decoded `AbTestHistoryEntryOut` body.

    Returns
    -------
    AbTestHistoryEntry
        The change; a `change` this release does not know is kept as it came.

    Raises
    ------
    InvalidResponse
        If a field a change always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        return AbTestHistoryEntry(
            change=_text(data["change"]),
            before=_maybe_arms(data["before"]),
            after=_maybe_arms(data["after"]),
            moved_share=_number(data["moved_share"]),
            at=_text(data["at"]),
            commit_sha=_maybe_text(data.get("commit_sha")),
            deployed_by=_maybe_text(data.get("deployed_by")),
        )
    except (AssertionError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a change of an A/B test")) from None


def ab_test_run_from_json(data: object) -> AbTestRun:
    """Build an `AbTestRun` from the platform API's JSON body.

    Parameters
    ----------
    data
        The decoded `AbTestRunOut` body.

    Returns
    -------
    AbTestRun
        The size of one arm of one run.

    Raises
    ------
    InvalidResponse
        If a field a size always has is missing or has the wrong type.
    """
    try:
        assert isinstance(data, dict)  # nosec B101 -- a non-object takes the error path below
        return AbTestRun(
            run_id=_maybe_text(data.get("run_id")),
            recorded_at=_text(data["recorded_at"]),
            table=_text(data["table"]),
            arm=_text(data["arm"]),
            entities=_number(data["entities"]),
            rows=_number(data["rows"]),
        )
    except (AssertionError, KeyError, TypeError, ValueError):
        raise InvalidResponse(_ODD.format(what="a group size of an A/B test")) from None


class ModelAbTestRuns:
    """The group sizes of each scoring run of a model's A/B test.

    Parameters
    ----------
    transport
        The shared HTTP transport.
    artifacts
        The client's artifacts, whose name handling the routes share.
    """

    def __init__(self, transport: HttpTransport, artifacts: Artifacts) -> None:
        self._transport = transport
        self._artifacts = artifacts

    # jscpd:ignore-start
    # Each read documents its own parameters, answers and refusals in the reference, in the same
    # words as its neighbours'; the code each one runs differs.
    def list(
        self,
        environment: str,
        qualified_name: str,
        test: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> AbTestRunPage:
        """List one page of a test's group sizes, newest recorded first.

        One item is one arm of one scoring run in one prediction table. `iter` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            The model, dot-joined ``"namespace.name"``.
        test
            The test's name, such as ``"retention_jan"``.
        limit
            Most items returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        AbTestRunPage
            The sizes of the prediction tables you may read, the cursor of the next page
            (`None` on the last), and how many tables you may not read (`hidden_tables`).

        Raises
        ------
        lakana.errors.PermissionDenied
            Without read access to the model (the same whether it exists or not).
        lakana.errors.NotFound
            When the name is no model's, or no test of that name ever ran on it (`code`
            ``ab_test_not_found``).
        lakana.errors.ValidationError
            For a `cursor` the server did not issue.
        lakana.errors.InvalidResponse
            When the answer is not a page of sizes as a Lakana server sends it.
        """
        response = self._transport.request(
            ROUTES["models.ab_tests.runs.list"],
            path_params={**self._artifacts._path_params(environment, qualified_name), "test": test},
            params=query_params(limit=limit, cursor=cursor),
        )
        body = _object(response, "a page of an A/B test's group sizes")
        items, next_cursor = _page(response, "a page of an A/B test's group sizes")
        hidden = body.get("hidden_tables")
        if isinstance(hidden, bool) or not isinstance(hidden, int):
            raise InvalidResponse(_ODD.format(what="a page of an A/B test's group sizes"))
        return AbTestRunPage(
            items=[ab_test_run_from_json(item) for item in items],
            next_cursor=next_cursor,
            hidden_tables=hidden,
        )

    def iter(
        self, environment: str, qualified_name: str, test: str, *, page_size: int = 100
    ) -> Iterator[AbTestRun]:
        """Yield every group size of a test, newest recorded first, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            The model, dot-joined ``"namespace.name"``.
        test
            The test's name.
        page_size
            Items per request (1 to 1,000).

        Returns
        -------
        Iterator of AbTestRun
            Each size, once.
        """
        return every_page(
            lambda cursor: self.list(
                environment, qualified_name, test, limit=page_size, cursor=cursor
            )
        )


class ModelAbTests:
    """A model's A/B tests, every change a deploy made to one, and their group sizes.

    Parameters
    ----------
    transport
        The shared HTTP transport.
    artifacts
        The client's artifacts, whose name handling the routes share.
    """

    def __init__(self, transport: HttpTransport, artifacts: Artifacts) -> None:
        self._transport = transport
        self._artifacts = artifacts
        self.runs = ModelAbTestRuns(transport, artifacts)
        """Each method takes the environment, the model's name, then the test's."""

    def _params(self, environment: str, qualified_name: str, test: str) -> dict[str, str]:
        """Build the path parameters that name one test.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            The model, dot-joined ``"namespace.name"``.
        test
            The test's name.

        Returns
        -------
        dict
            `env`, `path`, `name` and `test`.
        """
        return {**self._artifacts._path_params(environment, qualified_name), "test": test}

    def list(
        self,
        environment: str,
        qualified_name: str,
        *,
        status: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> AbTestPage:
        """List one page of a model's A/B tests, the newest started first.

        `iter` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            The model, dot-joined ``"namespace.name"``.
        status
            Only ``"running"`` or only ``"ended"`` tests; every test when `None`.
        limit
            Most tests returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`; send the same `status`.

        Returns
        -------
        AbTestPage
            Each test with its arms, its start, and the group sizes of its newest scoring run;
            and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            Without read access to the model (the same whether it exists or not).
        lakana.errors.NotFound
            When the name is no model's.
        lakana.errors.ValidationError
            For a `status` or a `cursor` the server does not take.
        lakana.errors.InvalidResponse
            When the answer is not a page of tests as a Lakana server sends it.
        """
        response = self._transport.request(
            ROUTES["models.ab_tests.list"],
            path_params=self._artifacts._path_params(environment, qualified_name),
            params=query_params(status=status, limit=limit, cursor=cursor),
        )
        items, next_cursor = _page(response, "the list of a model's A/B tests")
        return AbTestPage(
            items=[ab_test_from_json(item) for item in items], next_cursor=next_cursor
        )

    def iter(
        self,
        environment: str,
        qualified_name: str,
        *,
        status: str | None = None,
        page_size: int = 100,
    ) -> Iterator[AbTest]:
        """Yield every A/B test of a model, the newest started first, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            The model, dot-joined ``"namespace.name"``.
        status
            Only ``"running"`` or only ``"ended"`` tests; every test when `None`.
        page_size
            Tests per request (1 to 1,000).

        Returns
        -------
        Iterator of AbTest
            Each test, once.
        """
        return every_page(
            lambda cursor: self.list(
                environment, qualified_name, status=status, limit=page_size, cursor=cursor
            )
        )

    def get(self, environment: str, qualified_name: str, test: str) -> AbTest:
        """Show one A/B test of a model, with the group sizes of its newest scoring run.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            The model, dot-joined ``"namespace.name"``.
        test
            The test's name, such as ``"retention_jan"``.

        Returns
        -------
        AbTest
            The test.

        Raises
        ------
        lakana.errors.PermissionDenied
            If you may not read the model.
        lakana.errors.NotFound
            If no model has this name, or no test of that name ever ran on it in the
            environment (`code` ``ab_test_not_found``).
        lakana.errors.InvalidResponse
            If the server's answer is not what a Lakana server sends.
        """
        response = self._transport.request(
            ROUTES["models.ab_tests.get"],
            path_params=self._params(environment, qualified_name, test),
        )
        return ab_test_from_json(_object(response, "a model's A/B test"))

    def history(
        self,
        environment: str,
        qualified_name: str,
        test: str,
        *,
        limit: int | None = None,
        cursor: str | None = None,
    ) -> AbTestHistoryPage:
        """List one page of the changes of an A/B test, newest first.

        `iter_history` walks every page.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            The model, dot-joined ``"namespace.name"``.
        test
            The test's name.
        limit
            Most changes returned (1 to 1,000); `None` leaves it to the server (100).
        cursor
            A previous page's `next_cursor`.

        Returns
        -------
        AbTestHistoryPage
            Each change: what, the arms before and after, the share of entities that changed
            arm, when, the commit and who; and the cursor of the next page (`None` on the last).

        Raises
        ------
        lakana.errors.PermissionDenied
            Without read access to the model (the same whether it exists or not).
        lakana.errors.NotFound
            When the name is no model's, or no test of that name ever ran on it (`code`
            ``ab_test_not_found``).
        lakana.errors.ValidationError
            For a `cursor` the server did not issue.
        lakana.errors.InvalidResponse
            When the answer is not a page of changes as a Lakana server sends it.
        """
        response = self._transport.request(
            ROUTES["models.ab_tests.history"],
            path_params=self._params(environment, qualified_name, test),
            params=query_params(limit=limit, cursor=cursor),
        )
        items, next_cursor = _page(response, "the changes of an A/B test")
        return AbTestHistoryPage(
            items=[ab_test_change_from_json(item) for item in items], next_cursor=next_cursor
        )

    def iter_history(
        self, environment: str, qualified_name: str, test: str, *, page_size: int = 100
    ) -> Iterator[AbTestHistoryEntry]:
        """Yield every change of an A/B test, newest first, fetching pages as needed.

        Parameters
        ----------
        environment
            The environment name.
        qualified_name
            The model, dot-joined ``"namespace.name"``.
        test
            The test's name.
        page_size
            Changes per request (1 to 1,000).

        Returns
        -------
        Iterator of AbTestHistoryEntry
            Each change, once.
        """
        return every_page(
            lambda cursor: self.history(
                environment, qualified_name, test, limit=page_size, cursor=cursor
            )
        )


# jscpd:ignore-end
