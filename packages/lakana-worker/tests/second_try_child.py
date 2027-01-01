"""A scripted query child that behaves differently each time it is started.

``python second_try_child.py LOG BEHAVIOUR...``: the n-th start behaves as the n-th behaviour says
and first adds its request to the file `LOG`, one JSON document per line, with whether the temp
directory of every start before it is gone. It imports nothing of the project.

- ``ok:N``: a complete result of N rows, numbered from 0.
- ``fail:KIND:MESSAGE``: an error document of the query protocol.
- ``rows:N:KIND:MESSAGE``: N rows, then such a document.
- ``wait``: nothing, until it is asked to stop.
"""

from __future__ import annotations

import json
import os
import signal
import sys
import time

EOS = b"\xff\xff\xff\xff\x00\x00\x00\x00"


def _rows(count: int) -> bytes:
    """Build an Arrow stream of one batch.

    Parameters
    ----------
    count
        Its rows.

    Returns
    -------
    bytes
        The stream, with its end marker.
    """
    import pyarrow as pa  # late: the failures need none of it

    sink = pa.BufferOutputStream()
    schema = pa.schema([("id", pa.int64())])
    with pa.ipc.new_stream(sink, schema) as writer:
        writer.write_batch(pa.record_batch([pa.array(range(count), pa.int64())], schema=schema))
    return sink.getvalue().to_pybytes()


def _fail(kind: str, message: str) -> None:
    """End with an error document.

    Parameters
    ----------
    kind
        Its kind.
    message
        Its message.
    """
    document = {"lakana_query_error": 1, "kind": kind, "message": message}
    sys.stderr.write(json.dumps(document) + "\n")
    sys.stderr.flush()
    os._exit(3)


def main() -> None:
    """Behave as this start's behaviour says."""
    signal.signal(signal.SIGTERM, lambda signum, frame: os._exit(3))
    log, *behaviours = sys.argv[1:]
    request = json.loads(sys.stdin.buffer.read())
    earlier: list[dict[str, object]] = []
    if os.path.exists(log):
        with open(log) as lines:
            earlier = [json.loads(line) for line in lines]
    gone = not any(os.path.exists(str(start["temp_directory"])) for start in earlier)
    with open("usage.json", "w") as usage:
        usage.write('{"bytes_read": 10}')
    with open(log, "a") as lines:
        lines.write(json.dumps({**request, "earlier_gone": gone}) + "\n")
    name, *rest = behaviours[len(earlier)].split(":", 1)
    out = sys.stdout.buffer
    if name == "ok":
        out.write(_rows(int(rest[0])))
        out.flush()
    elif name == "rows":
        count, kind, message = rest[0].split(":", 2)
        out.write(_rows(int(count))[: -len(EOS)])
        out.flush()
        _fail(kind, message)
    elif name == "fail":
        _fail(*rest[0].split(":", 1))
    else:
        time.sleep(60)


if __name__ == "__main__":
    main()
