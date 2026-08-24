"""One process, one session. Everything it knows, it read off disk.

    python session.py <thread-id> "<message>"

Called twice by run.py, as two separate processes. That separation is the whole
scenario — in a single process a checkpointer is indistinguishable from a local
variable. Here session 2 shares exactly two things with session 1: a sqlite path
and a thread id. No pickled state, no warm object, no shared memory.

The graph is rebuilt from scratch on every start, because a graph is code. Only
the state is data, and only the state is restored.

Deps: langgraph, langgraph-checkpoint-sqlite. Verified against langgraph 1.2.11.
"""

from __future__ import annotations

import operator
import os
import sqlite3
import sys
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "_run" / "session.db"


class State(TypedDict, total=False):
    message: str
    # Reducer channel. Session 2 appends to what session 1 left behind.
    log: Annotated[list[str], operator.add]
    turns: int


def record(state: State) -> dict:
    """Increment a counter the node never received as input.

    `state["turns"]` is whatever the checkpointer restored. In a cold session it
    is absent and defaults to 0; in a resumed one it carries forward. Same code,
    different answer, decided entirely by what was on disk.
    """
    return {
        "log": [state["message"]],
        "turns": state.get("turns", 0) + 1,
    }


def build_graph(checkpointer):
    g = StateGraph(State)
    g.add_node("record", record)
    g.add_edge(START, "record")
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer)


def count_checkpoints(conn: sqlite3.Connection, thread_id: str) -> int:
    try:
        row = conn.execute(
            "SELECT count(*) FROM checkpoints WHERE thread_id = ?", (thread_id,)
        ).fetchone()
    except sqlite3.OperationalError:
        return 0  # table does not exist yet — nothing has ever been written
    return row[0]


def main() -> None:
    thread_id, message = sys.argv[1], sys.argv[2]

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    graph = build_graph(SqliteSaver(conn))
    config = {"configurable": {"thread_id": thread_id}}

    print(f"  pid      {os.getpid()}")
    print(f"  db       {DB_PATH.relative_to(HERE)}")
    print(f"  thread   {thread_id}")

    # Read before writing. This is the restore, and it happens before the graph
    # runs at all — get_state is a straight read of the last checkpoint.
    before = graph.get_state(config)
    if before.created_at is None:
        print("  restored nothing — cold thread, no checkpoint to read")
    else:
        print(
            f"  restored {before.values.get('turns', 0)} turn(s),"
            f" {count_checkpoints(conn, thread_id)} checkpoints,"
            f" last id ...{before.config['configurable']['checkpoint_id'][-8:]}"
        )
        for i, line in enumerate(before.values.get("log", []), 1):
            print(f"           {i}. {line}")

    print(f'  invoking "{message}"')
    result = graph.invoke({"message": message}, config)

    after = graph.get_state(config)
    print(
        f"  now      {result['turns']} turn(s),"
        f" {count_checkpoints(conn, thread_id)} checkpoints,"
        f" last id ...{after.config['configurable']['checkpoint_id'][-8:]}"
    )
    for i, line in enumerate(result["log"], 1):
        print(f"           {i}. {line}")

    conn.close()
    print("  process exits — nothing survives but the file")


if __name__ == "__main__":
    main()
