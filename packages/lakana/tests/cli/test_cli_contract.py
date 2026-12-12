"""Contract between the CLI's registered commands, its command map, and the SDK."""

from __future__ import annotations

import ast
from pathlib import Path

import typer

import lakana
from lakana.cli._commands import COMMANDS, LOCAL_COMMANDS
from lakana.cli.app import build_app
from lakana.resources.queries import QueryRun


def registered_commands(app: typer.Typer) -> set[str]:
    """Walk the app's command tree into space-separated command paths.

    Parameters
    ----------
    app
        The CLI app.

    Returns
    -------
    set of str
        Every leaf command, e.g. `{"sql", "env list", "table append"}`.
    """
    paths: set[str] = set()

    def walk(command: object, prefix: str) -> None:
        subcommands = getattr(command, "commands", None)
        if not subcommands:
            # The bare root (no commands registered at all, before
            # any command group is wired up) is not itself a
            # command, so it must not be recorded as one.
            if prefix:
                paths.add(prefix)
            return
        for name, sub in subcommands.items():
            walk(sub, f"{prefix} {name}".strip())

    walk(typer.main.get_command(app), "")
    return paths


def resolve_sdk_method(key: str) -> object:
    """Find the SDK callable a command-map key names.

    Parameters
    ----------
    key
        `"client.sql"`, `"query_run.status"`, `"<resource>.<method>"`, or
        `"<resource>.<sub-resource>.<method>"` (`"models.versions.list"`).

    Returns
    -------
    object
        The bound or unbound callable.
    """
    owner, *path = key.split(".")
    client = lakana.Client(url="http://x", token="lakana_pat_k_s")
    try:
        if owner == "client":
            return getattr(client, path[0])
        if owner == "query_run":
            return getattr(QueryRun, path[0])
        found: object = getattr(client, owner)
        for part in path:
            found = getattr(found, part)
        return found
    finally:
        client.close()


def test_every_registered_command_is_mapped_or_local() -> None:
    """No command exists outside the map (or the local-only set)."""
    unmapped = registered_commands(build_app()) - set(COMMANDS) - LOCAL_COMMANDS
    assert not unmapped, f"Commands missing from _commands.COMMANDS: {sorted(unmapped)}"


def test_every_mapped_command_is_registered() -> None:
    """The map names no command the app doesn't have."""
    missing = set(COMMANDS) - registered_commands(build_app())
    assert not missing, f"Mapped but not registered: {sorted(missing)}"


def test_every_mapped_sdk_method_exists() -> None:
    """Each map value names real SDK callables."""
    for command, keys in COMMANDS.items():
        assert keys, f"{command} maps to no SDK method"
        for key in keys:
            assert callable(resolve_sdk_method(key)), f"{command} -> {key}"


def _public_sdk_methods() -> set[str]:
    """Enumerate every public SDK method a CLI command must cover.

    Returns
    -------
    set of str
        Keys in the command map's format.
    """
    client = lakana.Client(url="http://x", token="lakana_pat_k_s")
    try:
        keys = {"client.sql", "client.whoami"}
        keys |= {f"query_run.{m}" for m in ("status", "wait", "result", "cancel", "page")}
        resources = [(attr, value) for attr, value in vars(client).items()]
        while resources:
            attr, resource = resources.pop()
            if attr.startswith("_") or not type(resource).__module__.startswith("lakana."):
                continue
            for method in dir(type(resource)):
                if not method.startswith("_") and callable(getattr(resource, method)):
                    keys.add(f"{attr}.{method}")
            # A resource's own resources (`client.models.versions`), by their dotted path.
            resources += [
                (f"{attr}.{name}", value)
                for name, value in vars(resource).items()
                if not name.startswith("_")
                and type(value).__module__.startswith("lakana.resources")
            ]
        return keys
    finally:
        client.close()


_TASK_ONLY = frozenset({"task_connections.get"})
"""SDK methods only a running task's own token is answered for: a command would only ever print
the refusal. `lakana.ingest` calls them inside the task; a person reads connections with
`lakana connection show`."""

_UI_ONLY = frozenset(
    {
        "catalog.tree",
        "catalog.languages",
        "queries.environments",
        "connections.environments",
        "access.managed_scopes",
    }
)
"""SDK methods that only feed a screen: the counts of the catalog tree (M7 part 3a) have no use in
a terminal, where `lakana table list` lists the same tables with `--under`; the environments a
person may query fill the query editor's environment picker (M7 part 4), where in a terminal
`--env` names one and `lakana env list` lists them; the environments whose connections a person
may read, and what they may do there, fill the Connections screen's environment filter and its
Add connection (M7 part 6), where in a terminal a refused command says why; the managed scopes a
policy manager may know mark the policies of Row filters & masks (M7 part 7), where in a terminal an
administrator runs `lakana access status` and a refused write names its file; the languages the
catalog has texts in fill the dialog for the language of catalog texts (#832), where in a terminal
`lakana me set --language` takes any tag."""

_ASSET_ONLY = frozenset({"tables.history", "tables.begin_upload", "models.store"})
"""SDK methods a Python asset's harness calls and no person runs by hand: a history version
loaded by hand would start at the request's time and invite one-off versions (#253). The route and
the SDK call are documented in the reference "Keeping the history of a dimension". A table write
in parts (#22) streams more rows than one request carries from a running program; a file from a
terminal is one `lakana load` or `lakana table append`. It is documented in the reference
"Loading a local file", "More rows than one request". A model version is stored only by the run of
the asset that trains it (`models.store`), with its training record."""


_COMMAND_PENDING = frozenset({"models.comparisons.list", "models.comparisons.iter"})
"""SDK methods whose command lands in the next pull request: the command arrives in slice 8 PR A
(`lakana model compare`), which maps them and empties this set."""


def test_every_public_sdk_method_has_a_command() -> None:
    """Completeness: no SDK capability is missing from the CLI (plan ruling 2)."""
    covered = {key for keys in COMMANDS.values() for key in keys}
    exempt = _TASK_ONLY | _ASSET_ONLY | _UI_ONLY | _COMMAND_PENDING
    missing = _public_sdk_methods() - covered - exempt
    assert not missing, f"SDK methods with no CLI command: {sorted(missing)}"


def test_every_local_command_is_registered() -> None:
    """`login`, `logout` and the `profile` commands exist."""
    assert registered_commands(build_app()) >= LOCAL_COMMANDS


def test_the_commands_the_core_message_tests_may_name_exist() -> None:
    """The core test cannot import the CLI, so its hand-written list is checked from here."""
    source = Path(__file__).parents[3] / "lakana-core" / "tests" / "test_runs_checks.py"
    listed: set[str] = set()
    for node in ast.parse(source.read_text()).body:
        if isinstance(node, ast.Assign) and [
            t.id for t in node.targets if isinstance(t, ast.Name)
        ] == ["_COMMANDS"]:
            listed = set(ast.literal_eval(node.value))
    assert listed, "the list of commands that the message tests may name was not found"
    assert listed <= registered_commands(build_app())
