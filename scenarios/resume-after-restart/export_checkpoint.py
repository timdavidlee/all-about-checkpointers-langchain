"""Serialize one thread's latest checkpoint to a portable file.

    python export_checkpoint.py <thread-id> [dest-dir]

Not a file copy. `get_tuple` returns a deserialized `CheckpointTuple`; this
re-serializes it with the saver's own serde and writes the bytes out. What lands
on disk is the checkpoint, not the sqlite database that happened to hold it.

`serde.dumps_typed` returns `(type_tag, bytes)`. Keep the tag — `loads_typed`
needs it to decode. For a checkpoint it comes back `"msgpack"`.

So the envelope is msgpack too, via `ormsgpack` — the same library the serde uses
internally, a hard dependency of langgraph-checkpoint. Wrapping an already-binary
payload in JSON forces base64, which inflates the payload by a third and the
whole file by a quarter. The run prints both sizes.

Writes two files to `dest-dir` (default `_run/`):

  checkpoint.msgpack   the artifact. What `import_session.py` loads.
  checkpoint.json      a decoded view. Payloads unpacked so the thing is
                       readable. Not loadable — decoding is lossy for anything
                       msgpack holds that JSON does not.

Deps: langgraph-checkpoint-sqlite, ormsgpack. Verified against
langgraph-checkpoint 4.2.0, ormsgpack 1.12.2.
"""

from __future__ import annotations

import base64
import json
import sqlite3
import sys
from pathlib import Path

import ormsgpack
from langchain_core.messages import BaseMessage
from langgraph.checkpoint.sqlite import SqliteSaver

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "_run" / "session.db"


def encode(saver, obj) -> dict[str, object]:
    """Keep the tag next to the bytes. Raw bytes — msgpack has a binary type."""
    type_tag, payload = saver.serde.dumps_typed(obj)
    return {"type": type_tag, "payload": payload}


def jsonable(obj: object) -> object:
    """Last resort for values JSON will not take.

    Messages get their real fields — the transcript is what the sample exists to
    show, and `repr` would flatten it to one quoted line. Anything else falls
    back to `repr`, which is lossy and fine: this view is for eyes.
    """
    if isinstance(obj, BaseMessage):
        return obj.model_dump(exclude_none=True)
    return repr(obj)


def readable(saver, envelope: dict) -> dict:
    """The same envelope with its payloads decoded. For eyes, not for `put`."""
    return {
        **{k: v for k, v in envelope.items() if not isinstance(v, dict)},
        "checkpoint": saver.serde.loads_typed(
            (envelope["checkpoint"]["type"], envelope["checkpoint"]["payload"])
        ),
        "metadata": saver.serde.loads_typed(
            (envelope["metadata"]["type"], envelope["metadata"]["payload"])
        ),
    }


def main() -> None:
    thread_id = sys.argv[1]
    dest = HERE / (sys.argv[2] if len(sys.argv) > 2 else "_run")
    dest.mkdir(parents=True, exist_ok=True)
    blob_path = dest / "checkpoint.msgpack"
    view_path = dest / "checkpoint.json"

    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    saver = SqliteSaver(conn)
    config = {"configurable": {"thread_id": thread_id}}

    tup = saver.get_tuple(config)
    if tup is None:
        raise SystemExit(f"no checkpoint for thread {thread_id!r}")

    envelope = {
        "thread_id": thread_id,
        "checkpoint_ns": tup.config["configurable"].get("checkpoint_ns", ""),
        "checkpoint_id": tup.checkpoint["id"],
        "parent_checkpoint_id": (tup.parent_config or {})
        .get("configurable", {})
        .get("checkpoint_id"),
        # channel_values rides inside the checkpoint. Serializing the tuple
        # whole is what makes this portable — no separate blob table to chase.
        "checkpoint": encode(saver, tup.checkpoint),
        "metadata": encode(saver, tup.metadata),
    }
    blob_path.write_bytes(ormsgpack.packb(envelope))
    view_path.write_text(
        json.dumps(
            readable(saver, envelope), indent=2, sort_keys=True, default=jsonable
        )
        + "\n"
    )

    # What the JSON-plus-base64 version would have cost, for comparison only.
    as_json = json.dumps(
        {
            **envelope,
            "checkpoint": base64.b64encode(envelope["checkpoint"]["payload"]).decode(),
            "metadata": base64.b64encode(envelope["metadata"]["payload"]).decode(),
        }
    )

    print(f"  source   {DB_PATH.relative_to(HERE)} (thread {thread_id})")
    print(f"  exported {blob_path.relative_to(HERE)}")
    print(f"  view     {view_path.relative_to(HERE)}")
    print(f"  id       ...{tup.checkpoint['id'][-8:]}")
    print(f"  channels {', '.join(sorted(tup.checkpoint['channel_values']))}")
    size = blob_path.stat().st_size
    print(f"  size     {size:,} B msgpack")
    print(
        f"           {len(as_json):,} B if wrapped in JSON with base64"
        f" (+{len(as_json) / size - 1:.0%})"
    )

    conn.close()


if __name__ == "__main__":
    main()
