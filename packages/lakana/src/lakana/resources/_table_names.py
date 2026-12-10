"""Split a table's dotted name into the namespace and the name the routes take."""

from __future__ import annotations

from lakana.errors import ValidationError


def split_table_name(qualified_name: str) -> tuple[str, str]:
    """Split a `"namespace.table"` string into its namespace and table name.

    Parameters
    ----------
    qualified_name
        A dot-joined `"namespace.table"` string. Split on the *last* `.`,
        so a dotted namespace (`"gold.finance.sales"` -> namespace
        `"gold.finance"`, table `"sales"`) is handled correctly.

    Returns
    -------
    tuple of str
        `(namespace, name)`.

    Raises
    ------
    ValidationError
        If `qualified_name` has no `.` separator at all.
    """
    namespace, separator, name = qualified_name.rpartition(".")
    if not separator:
        raise ValidationError(f"Expected a dotted 'namespace.table' name, got {qualified_name!r}.")
    return namespace, name
