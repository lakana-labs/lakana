"""Generate the CLI, settings, REST API and SDK references of the documentation site from the code.

The CLI reference is written from the Typer app (every command and sub-command, with its
arguments, options and help text, in the app's order): ``docs/site/reference/cli.md`` is the
index with the options for every command, ``reference/cli/commands.md`` has the commands outside
a group, and ``reference/cli/lakana-<group>.md`` is one page per command group.
``docs/site/reference/settings.md`` is written from the settings models of lakana-core and
lakana-server (every ``LAKANA_*`` variable with its type, default, reader and description,
taken from the ``Parameters`` section of the model's docstring).
``docs/site/reference/openapi.json`` is the OpenAPI document of the platform REST API (every
route under ``/api/``; the Iceberg REST catalog is versioned by the Iceberg specification and
left out), the snapshot ``scripts/openapi_diff.py`` compares in CI. From that document,
``reference/rest/<tag>.md`` is one page per OpenAPI tag, and the ``rest-pages`` region of
``reference/rest-api.md`` lists them. The Python SDK reference, ``reference/sdk/``, is written
from the docstrings of the ``lakana`` package: an index of its exports and the client's
resources, the client, the errors, one page per module of the exported functions and one per
module of the client's resources.

The script also owns the directories in ``OWNED_DIRS`` (a page there that the code no longer
produces is deleted) and the ``api-nav`` region of ``mkdocs.yml``, the lines between the
``generated:begin api-nav`` and ``generated:end api-nav`` markers, which list the API reference.

No page is edited by hand. ``--check`` writes nothing and fails when a page differs from
what the code produces, or is left over in an owned directory, naming the file and the command
that regenerates it. The Markdown pages
contain no fenced or indented code, because the block checker (``scripts/docs_blocks.py``) can
only judge blocks that a person marked.

The work is done in ``scripts/reference/``: ``text`` (what every part uses), ``cli``,
``settings``, ``rest``, ``sdk``, and ``site``, which writes or checks the pages (`main`).

Usage: ``uv run python scripts/generate_reference.py [--check]``
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1])


def run(argv: Sequence[str] | None = None) -> int:
    """Run the generator, also when Python runs this file as a script.

    Run as a file, Python puts ``scripts/`` first on the module path, not the repository root,
    so the ``scripts.reference`` package is found only once the root is on it.

    Parameters
    ----------
    argv
        Command-line arguments; ``None`` reads ``sys.argv``.

    Returns
    -------
    int
        The exit status of `scripts.reference.site.main`.
    """
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)
    from scripts.reference.site import main

    return main(argv)


if __name__ == "__main__":
    sys.exit(run())
