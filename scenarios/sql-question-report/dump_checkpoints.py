"""Serialize a thread's whole checkpoint series to JSON, one file per variant.

    python dump_checkpoints.py       # from scenarios/sql-question-report/

Run either driver first — this reads the SQLite files they leave in `_run/`.
Missing DB is skipped, not an error.

Absolute paths under the repo root are rewritten to `<repo>`. Checkpoint ids,
timestamps, and channel versions are left as they ran — they are the point.

Output lands in `samples/`, ordered oldest checkpoint first (`SqliteSaver.list`
yields newest first; this reverses it so the file reads as a timeline).

Watch three things in the printed summary:
  1. Checkpoint count matches what the drivers report. 24 DAG, 28 agent — the
     three SQL turns cost 7 apiece either way; the clock turn costs 3 and 7.
  2. Bytes per checkpoint. The agent variant carries a growing message
     transcript, the DAG variant a typed `turns` list. Same behavior, very
     different payload size.
  3. Which channels each checkpoint touches. `updated_channels` is the write
     the superstep actually committed; `channel_values` is everything live.
     Step 19 in the DAG dump is the clock turn: `clock,turns`, one superstep.

Deps: langgraph, langgraph-checkpoint-sqlite. From the repo-root pyproject.
"""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Send

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
RUN_DIR = HERE / "_run"
SAMPLES_DIR = HERE / "samples"
THREAD_ID = "analyst-session-1"

VARIANTS = {
    "dag": "dag-checkpoints.db",
    "agent": "agent-checkpoints.db",
}


def fallback(obj: Any) -> Any:
    """Last resort for `json.dumps`. Called only on non-JSON-native values.

    Order matters. Messages and tool calls are pydantic and know how to make
    themselves JSON-safe; ask them first. Anything with no honest encoding gets
    its repr, tagged — a sample that dumps is worth more than one that raises on
    an object nobody anticipated.
    """
    if isinstance(obj, Send):
        # The `__pregel_tasks` channel holds these. Tagged rather than repr'd so
        # the pushed payload stays inspectable.
        return {"__send__": {"node": obj.node, "arg": obj.arg, "timeout": obj.timeout}}
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, datetime | date):
        return obj.isoformat()
    if isinstance(obj, set | frozenset):
        return sorted(obj, key=repr)
    if isinstance(obj, bytes):
        return {"__bytes__": obj.decode("utf-8", errors="replace")}
    return {"__repr__": repr(obj)}


def as_record(tup: Any) -> dict[str, Any]:
    """One checkpoint tuple, flattened into something readable.

    `pending_writes` is a list of 3-tuples upstream — (task_id, channel, value).
    Named here, because a bare triple in a JSON array teaches nothing.
    """
    return {
        "config": tup.config,
        "parent_config": tup.parent_config,
        "metadata": tup.metadata,
        "checkpoint": tup.checkpoint,
        "pending_writes": [
            {"task_id": task_id, "channel": channel, "value": value}
            for task_id, channel, value in (tup.pending_writes or [])
        ],
    }


def dump(variant: str, db_name: str) -> None:
    db_path = RUN_DIR / db_name
    if not db_path.exists():
        print(f"  {variant:<6} skipped — no {db_path.relative_to(HERE)}")
        return

    conn = sqlite3.connect(db_path, check_same_thread=False)
    saver = SqliteSaver(conn)
    config = {"configurable": {"thread_id": THREAD_ID}}

    # Oldest first. Reads as a timeline that way.
    tuples = list(saver.list(config))[::-1]
    payload = {
        "thread_id": THREAD_ID,
        "variant": variant,
        "saver": "langgraph.checkpoint.sqlite.SqliteSaver",
        "source_db": str(db_path.relative_to(HERE)),
        "order": "oldest first",
        "checkpoint_count": len(tuples),
        "checkpoints": [as_record(t) for t in tuples],
    }
    conn.close()

    # `db_path` is a checkpointed channel holding an absolute path. Machine
    # noise in a committed sample, and it churns per clone location.
    text = json.dumps(payload, indent=2, sort_keys=True, default=fallback) + "\n"
    text = text.replace(str(REPO_ROOT), "<repo>")
    out = SAMPLES_DIR / f"{variant}-thread-checkpoints.json"
    out.write_text(text)

    size = len(text.encode())
    print(
        f"  {variant:<6} {len(tuples):>3} checkpoints  "
        f"{size / 1024:>7.1f} KB  {size / max(1, len(tuples)) / 1024:>5.1f} KB each"
        f"  -> {out.relative_to(HERE)}"
    )
    for t in tuples:
        cp, meta = t.checkpoint, t.metadata
        updated = ",".join(cp.get("updated_channels") or []) or "-"
        print(
            f"      step {meta.get('step')!s:>3}  {meta.get('source', ''):<6} "
            f"updated={updated:<28} live={len(cp['channel_values'])}"
            f"  pending={len(t.pending_writes or [])}"
        )


def main() -> None:
    SAMPLES_DIR.mkdir(exist_ok=True)
    print(f"thread '{THREAD_ID}'")
    for variant, db_name in VARIANTS.items():
        dump(variant, db_name)


if __name__ == "__main__":
    main()
