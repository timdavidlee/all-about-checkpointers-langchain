"""Same rows held, two channel types. Quadratic bytes versus linear.

One thread, one graph, two nodes per turn appending 200 rows each. Runs twice:
the accumulating channel under `operator.add`, then under `DeltaChannel`.

Look at: `rows held` is identical on every line — both variants hold the same
state. `ckpt db` is not. A checkpoint stores full channel values, so every
superstep rewrites the whole accumulated list and turn N pays for turns 1..N
again. `DeltaChannel` stores a sentinel plus the writes and reconstructs by
walking ancestors, so the same state costs linear bytes.

`DeltaChannel` is beta in langgraph 1.2.11. On-disk representation and the
`get_delta_channel_history` saver contract may change. See
notes/delta-channel.md before reaching for it.

Deps: langgraph, langgraph-checkpoint-sqlite. Verified against langgraph
1.2.11, langgraph-checkpoint 4.2.0, Python 3.14.
"""

from __future__ import annotations

import operator
import os
import shutil
import sqlite3
import tempfile
from typing import Annotated, Any

from langgraph.channels.delta import DeltaChannel
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

ROW = {
    "id": 0,
    "product": "widget-alpha",
    "region": "west",
    "amount": 1234.56,
    "order_date": "2024-06-01",
    "customer": "acme industrial supply co",
}
CHUNK = 200


def chunk(seq: int) -> list[dict[str, Any]]:
    return [dict(ROW, id=seq * CHUNK + i) for i in range(CHUNK)]


def delta_reducer(state: list, writes: list) -> list:
    """`(state, batch_of_writes) -> new_state`, not `(state, one_write)`.

    Must be batching-invariant: `f(f(s, xs), ys) == f(s, xs + ys)`. Replay folds
    ancestor writes in larger batches than they were produced in, and a reducer
    that noticed the difference would reconstruct the wrong state.
    """
    flat: list[Any] = []
    for w in writes:
        flat.extend(w) if isinstance(w, list) else flat.append(w)
    return (state or []) + flat


class AddState(TypedDict):
    turn: int
    rows: Annotated[list, operator.add]


class DeltaState(TypedDict):
    turn: int
    rows: Annotated[list, DeltaChannel(delta_reducer)]


def build(schema: type, saver: SqliteSaver):
    def first(state):
        return {"rows": chunk(state["turn"])}

    def second(state):
        return {"rows": chunk(state["turn"] + 100)}

    graph = StateGraph(schema)
    graph.add_node("first", first)
    graph.add_node("second", second)
    graph.add_edge(START, "first")
    graph.add_edge("first", "second")
    graph.add_edge("second", END)
    return graph.compile(checkpointer=saver)


def measure(schema: type, turns: int) -> tuple[int, int, int]:
    """Run `turns` turns on a throwaway db. Return rows held, checkpoints, bytes."""
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "checkpoints.db")
    conn = sqlite3.connect(path, check_same_thread=False)
    saver = SqliteSaver(conn)
    app = build(schema, saver)
    config = {"configurable": {"thread_id": "one"}}

    for turn in range(turns):
        app.invoke({"turn": turn, "rows": []}, config)

    held = len(app.get_state(config).values["rows"])
    count = len(list(saver.list(config)))
    conn.close()
    size = os.path.getsize(path)
    shutil.rmtree(tmp)
    return held, count, size


def main() -> None:
    print(f"  {CHUNK} rows per node, 2 nodes per turn, one thread\n")
    header = (
        f"  {'channel':<14}{'turns':>6}{'rows held':>12}{'ckpts':>7}{'ckpt db':>11}"
    )
    print(header)
    baseline: dict[int, int] = {}
    for turns in (2, 4, 8, 16):
        for schema, label in ((AddState, "operator.add"), (DeltaState, "DeltaChannel")):
            held, count, size = measure(schema, turns)
            ratio = ""
            if label == "operator.add":
                baseline[turns] = size
            else:
                ratio = f"   {baseline[turns] / size:.0f}x smaller"
            print(
                f"  {label:<14}{turns:>6}{held:>12,}{count:>7}"
                f"{size / 1024:>8.1f} KB{ratio}"
            )
        print()


if __name__ == "__main__":
    main()
