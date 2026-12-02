"""What `lakana table rename` and `lakana ns rename` share: reading the name by its parts."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated

import typer

from lakana.cli._state import CliError

PARTS = Annotated[
    bool,
    typer.Option(
        "--parts",
        help="Each argument is one part of the name, so a part with a dot in it is named exactly.",
    ),
]
"""`--parts`: each argument is one part of the name."""


def name_parts(names: Sequence[str], parts: bool, what: str) -> list[str]:
    """Read the name a rename gives: one dotted argument, or one argument per part.

    Parameters
    ----------
    names
        The arguments.
    parts
        `--parts`: each argument is one part.
    what
        The command's name, for the message, such as ``table rename``.

    Returns
    -------
    list of str
        The parts, outermost first.

    Raises
    ------
    CliError
        If several arguments are given without `--parts`.
    """
    if parts:
        return list(names)
    if len(names) != 1:
        raise CliError(
            f"Give the name as one dotted argument, or pass --parts and give each part as its "
            f"own argument: lakana {what} --parts PART... --to NEW_NAME."
        )
    return names[0].split(".")
