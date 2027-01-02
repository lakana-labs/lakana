"""Check what the manifest is to state about new data files against the values they hold.

Queries leave out a file whose stated bounds rule a value out, and an incremental load goes on from
the highest stated value (`watermark`). So before a compaction commits, the entry of each new file
is compared with the values that `row_compare` has just read from it. The replaced files' entries
play no part: they may state less, or have been written under other settings.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
from pyiceberg.conversions import from_bytes
from pyiceberg.manifest import DataFile
from pyiceberg.types import NestedField, PrimitiveType


class StatedBounds:
    """The lowest and the highest value of each field of new files, gathered while they are read.

    Parameters
    ----------
    files
        The files, as the manifest is to describe them.
    """

    def __init__(self, files: Sequence[DataFile]) -> None:
        self._stated = [(file.lower_bounds or {}, file.upper_bounds or {}) for file in files]
        self._found: list[dict[int, tuple[Any, Any]]] = [{} for _ in files]

    def look(self, number: int, field_id: int, values: pa.Array) -> None:
        """Take note of some values.

        Parameters
        ----------
        number
            Which file they are from.
        field_id
            The innermost field.
        values
            Its values, of the type `row_compare` gives them.
        """
        bounds = [side[field_id] for side in self._stated[number] if field_id in side]
        if not bounds:
            return
        if pa.types.is_floating(values.type):
            values = values.drop_null()
            values = values.filter(
                pc.call_function("invert", [pc.call_function("is_nan", [values])])
            )
        elif pa.types.is_date32(values.type):
            values = values.view(pa.int32())
        elif pa.types.is_temporal(values.type):
            values = values.view(pa.int64())
        ends = pc.call_function("min_max", [values]).as_py()
        low, high = ends["min"], ends["max"]
        if low is None:
            return
        if isinstance(low, (str, bytes)):
            # More than is stated makes no difference to `is_right`, and could be very long.
            longest = 1 + max(map(len, bounds))
            low, high = low[:longest], high[:longest]
        found = self._found[number]
        if field_id in found:
            low, high = min(low, found[field_id][0]), max(high, found[field_id][1])
        found[field_id] = low, high

    def is_right(self, number: int, field: NestedField) -> bool:
        """Compare what is stated with what was found, when a file was read to its end.

        Parameters
        ----------
        number
            Which file.
        field
            An innermost field.

        Returns
        -------
        bool
            Whether each stated bound is the lowest or the highest value. One of a text or of
            bytes may be cut, so it only has to lie outside or on the values. A bound that is not
            stated, or is NaN, rules no value out.
        """
        kind = field.field_type
        assert isinstance(kind, PrimitiveType)  # nosec B101 -- an innermost field
        found = self._found[number].get(field.field_id)
        for upper, side in enumerate(self._stated[number]):
            raw = side.get(field.field_id)
            if raw is None:
                continue
            try:
                bound = from_bytes(kind, raw)
            except Exception:  # stated in a way that no reader understands
                return False
            if isinstance(bound, float) and math.isnan(bound):
                continue
            if found is None:
                return False
            value = found[upper]
            if isinstance(bound, (str, bytes)):
                low, high = (value, bound) if upper else (bound, value)
                if low > high:
                    return False
            elif bound != value:
                return False
        return True
