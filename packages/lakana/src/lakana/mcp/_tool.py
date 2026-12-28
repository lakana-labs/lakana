"""What a tool of the MCP server is, and the parameters several of them share."""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import threading
from collections.abc import Callable, Generator, Mapping
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from lakana.client import Client
from lakana.mcp._answers import Json, Shown, document_schema, list_schema

MAX_ITEMS = 100
"""The most entries of one page."""

EnvironmentName = Annotated[
    str, Field(min_length=1, description="The environment, such as dev; list_environments has them")
]
TableName = Annotated[
    str, Field(min_length=1, description="The table's dotted name, such as gold.dim_store")
]
Lang = Annotated[
    str | None,
    Field(
        description="Show labels and descriptions in this language, such as de or fr-CH; without "
        "it, in the language set in Lakana for whoever is signed in"
    ),
]
Limit = Annotated[int, Field(ge=1, le=MAX_ITEMS, description="The most entries of the page")]
Cursor = Annotated[
    str | None,
    Field(description="next_cursor of the previous page, sent with the same other arguments"),
]


class Arguments(BaseModel):
    """The arguments of a tool; one it does not know is refused."""

    model_config = ConfigDict(extra="forbid")


class Places:
    """How many calls may ask the API at the same time.

    Parameters
    ----------
    count
        So many.
    everyone
        The places of all identities together: each place here also takes one there.
    """

    def __init__(self, count: int, everyone: Places | None = None) -> None:
        self._free = count
        self._changed = threading.Condition()
        self._everyone = everyone

    def take(self, left: threading.Event) -> bool:
        """Wait for a place.

        Parameters
        ----------
        left
            Ends the waiting, once `wake` is called, when it is set.

        Returns
        -------
        bool
            Whether there is one; `False` when nobody waits for the call any more.
        """
        with self._changed:
            self._changed.wait_for(lambda: self._free > 0 or left.is_set())
            if left.is_set():
                return False
            self._free -= 1
        if self._everyone is None or self._everyone.take(left):
            return True
        self._give_own()
        return False

    def give(self) -> None:
        """Give a place back."""
        if self._everyone is not None:
            self._everyone.give()
        self._give_own()

    def _give_own(self) -> None:
        """Give a place of this identity back."""
        with self._changed:
            self._free += 1
            self._changed.notify()

    def wake(self) -> None:
        """Let every call that waits for a place look whether it is still wanted."""
        with self._changed:
            self._changed.notify_all()
        if self._everyone is not None:
            self._everyone.wake()


@dataclass(eq=False)
class Call:
    """One call of a tool.

    Parameters
    ----------
    client
        The client to ask with.
    left
        Set, by `leave`, once nobody waits for the answer any more: the agent cancelled the call
        or left.
    places
        Lets so many calls ask the API at the same time.
    holds
        Whether the call has one of the places. One that nobody waits for goes on without: all
        it still has to do is to cancel its query, and that must not wait for slower calls.
    protected
        The protected environments in which a tool behind ``--allow`` may act.
    sign_in
        What to do when Lakana refuses the token of the client.
    sent
        How to see what became of a change, from the moment its request may have reached Lakana;
        `None` before, and again when Lakana refused it.
    agreed
        What the person was shown and agreed to; `None` when nobody was asked.
    changed
        What the question would say now, when that is no longer what they agreed to.
    """

    client: Client
    left: threading.Event = dataclasses.field(default_factory=threading.Event)
    places: Places = dataclasses.field(default_factory=lambda: Places(1))
    holds: bool = False
    protected: frozenset[str] = frozenset()
    sign_in: str = ""
    sent: str | None = None
    agreed: Question | None = None
    changed: Question | None = None

    def leave(self) -> None:
        """Say that nobody waits for the answer any more."""
        self.left.set()
        self.places.wake()

    @contextlib.contextmanager
    def asking(self) -> Generator[bool]:
        """Hold a place while the tool runs.

        Yields
        ------
        bool
            Whether the tool is still wanted.
        """
        self.holds = self.places.take(self.left)
        try:
            yield self.holds
        finally:
            if self.holds:
                self.places.give()

    @contextlib.contextmanager
    def resting(self) -> Generator[None]:
        """Give the place to another call while this one asks nothing, and then take one again.

        Yields
        ------
        None
            While the place is free.
        """
        self.holds = False
        self.places.give()
        try:
            yield
        finally:
            self.holds = self.places.take(self.left)


@dataclass(frozen=True)
class Question:
    """What a person is asked before a tool changes something.

    Parameters
    ----------
    does
        What happens when they agree; fixed text.
    about
        What it happens to: names of the package's own, each with a value that may come from
        anybody, or with `None` where the name is a whole sentence. Everything the call sends is
        in it.
    protected
        Whether the environment it happens in is protected: then nothing happens without a yes.
    """

    does: str
    about: tuple[tuple[str, str | None], ...]
    protected: bool


@dataclass(frozen=True)
class Tool:
    """One tool of the server.

    Parameters
    ----------
    name
        Its name.
    title
        A short name for people.
    description
        What it answers and when to use it, for the agent and the reference.
    arguments
        The model of its arguments.
    answer
        The data class that the answer shows, or whose entries it lists: the SDK's, or one of
        this package where an answer joins several of them.
    listed
        Whether the answer is a list of `answer`.
    fields
        The fields of `answer` that are shown. A field the SDK gains later is not, until it is
        named here: what is shown goes to the provider of the agent's model, and is promised.
    notes
        What an agent must know about single fields, by their dotted path: part of the answer's
        schema, and shown on the reference page instead of the SDK's text.
    run
        Asks Lakana and builds the answer; called with the call, the arguments and `fields`.
    read_only
        Whether it changes nothing in Lakana but its records of what was asked, such as the
        history of queries and the audit log.
    destructive
        Whether it may end, replace or remove something; only for a tool that is not
        `read_only`.
    idempotent
        Whether a second call with the same arguments changes nothing more; only for a tool that
        is not `read_only`.
    data
        Whether its answer holds rows of tables or what a task printed. ``--metadata-only``
        leaves it out.
    quoting
        The fields, by their dotted path, whose text may quote a value of a table, such as the
        error of a failed query. ``--metadata-only`` shows them as `None`.
    waits
        Whether it may wait for a query or a dry run to end, and so takes longer than its requests.
    allow
        The values of ``--allow`` that offer it, any of them; empty for a tool that is always
        offered.
    question
        Checks a call that changes something and says what to ask the person first; `None` for a
        tool that changes nothing.
    """

    name: str
    title: str
    description: str
    arguments: type[Arguments]
    answer: type
    listed: bool
    fields: Shown
    run: Callable[[Call, Any, Shown], Json]
    read_only: bool = True
    destructive: bool = False
    idempotent: bool = False
    data: bool = False
    quoting: tuple[str, ...] = ()
    waits: bool = False
    allow: tuple[str, ...] = ()
    question: Callable[[Call, Any], Question] | None = None
    notes: Mapping[str, str] = dataclasses.field(default_factory=dict)

    def input_schema(self) -> Json:
        """Describe the arguments.

        Returns
        -------
        dict
            Their JSON schema, without the names and docstrings of the Python classes.
        """
        schema = self.arguments.model_json_schema()
        schema.pop("title", None)
        schema.pop("description", None)
        for argument in schema["properties"].values():
            argument.pop("title", None)
        return schema

    def output_schema(self) -> Json:
        """Describe the answer.

        Returns
        -------
        dict
            Its JSON schema.
        """
        schema = list_schema if self.listed else document_schema
        described = copy.deepcopy(schema(self.answer, self.fields))
        for path, note in self.notes.items():
            place = described
            for name in path.split("."):
                place = _object_in(place)["properties"][name]
            place["description"] = note
        return described


def _object_in(schema: Json) -> Json:
    """Find the object that a place of a schema holds.

    Parameters
    ----------
    schema
        The schema of an object, of a list of them, or of either or `None`.

    Returns
    -------
    dict
        The schema of the object.
    """
    for option in schema.get("anyOf", ()):
        if option["type"] != "null":
            schema = option
    return _object_in(schema["items"]) if "items" in schema else schema


def question_of(name: str, arguments: Arguments) -> list[object]:
    """Say what was asked, to tie a cursor to it.

    Parameters
    ----------
    name
        The tool's name.
    arguments
        Its arguments.

    Returns
    -------
    list
        The name and every argument that decides the answer.
    """
    return [name, arguments.model_dump(exclude={"cursor", "limit"})]
