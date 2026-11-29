"""Quoting table and column names for the SQL that `projects` builds.

A leaf module: the generated checks (`model_checks`) and the point-in-time join
(`point_in_time`) both quote every identifier they name, so a column named like a keyword, or
with a space or a quote in it, still runs.
"""

from __future__ import annotations


def quote_identifier(identifier: str) -> str:
    """Quote one identifier for DuckDB.

    Parameters
    ----------
    identifier
        A table part or a column name.

    Returns
    -------
    str
        The identifier in double quotes, inner quotes doubled.
    """
    return '"' + identifier.replace('"', '""') + '"'


def quote_table(dotted: str) -> str:
    """Quote a dotted table name part by part.

    Parameters
    ----------
    dotted
        ``ns.table`` or a deeper namespace.

    Returns
    -------
    str
        The quoted name.
    """
    return ".".join(quote_identifier(part) for part in dotted.split("."))
