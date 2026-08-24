"""A checkpoint is not the whole durable record. Pending writes are the rest.

Two nodes run in one superstep: `charge` does non-idempotent work, `review`
calls `interrupt()`. The pause commits a checkpoint *and* the writes of the
tasks that already finished in that superstep.

Restores the pause twice into an empty saver — once carrying the pending writes,
once without — and resumes both.

Look at: `charged` is identical either way. The side-effect log is not. Drop the
pending writes and `charge` runs a second time; the resulting state cannot tell
you it happened. Then the durability table: `"exit"` writes one checkpoint per
`invoke` instead of one per superstep, so a crash mid-run rewinds to the start
of the run rather than to the last step.

Deps: langgraph, langgraph-checkpoint-sqlite. Verified against langgraph
1.2.11, langgraph-checkpoint 4.2.0, Python 3.14.
"""

from __future__ import annotations

import copy
import operator
import os
import shutil
import sqlite3
import tempfile
from typing import Annotated

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from typing_extensions import TypedDict

SIDE_EFFECTS: list[str] = []


class State(TypedDict):
    question: str
    sql: str
    charged: Annotated[list, operator.add]
    turns: Annotated[list, operator.add]


def build(saver):
    def plan(state):
        return {"sql": f"SELECT ... /* {state['question']} */"}

    def charge(state):
        # Stands in for anything you cannot afford to do twice: a payment, an
        # email, a row inserted somewhere the checkpointer does not own.
        SIDE_EFFECTS.append(state["question"])
        return {"charged": [state["question"]]}

    def review(state):
        return {"sql": interrupt({"approve": state["sql"]})}

    def execute(state):
        return {"turns": [{"q": state["question"], "sql": state["sql"]}]}

    graph = StateGraph(State)
    for name, fn in (("plan", plan), ("charge", charge), ("review", review)):
        graph.add_node(name, fn)
    graph.add_node("execute", execute)
    graph.add_edge(START, "plan")
    # Fan out. Both land in the same superstep, so one of them finishes while
    # the other is still parked on the interrupt.
    graph.add_edge("plan", "charge")
    graph.add_edge("plan", "review")
    graph.add_edge("charge", "execute")
    graph.add_edge("review", "execute")
    graph.add_edge("execute", END)
    return graph.compile(checkpointer=saver)


def restore_and_resume(source, label: str, keep_writes: bool) -> None:
    SIDE_EFFECTS.clear()
    saver = InMemorySaver()
    app = build(saver)
    parent_id = (
        (source.parent_config or {}).get("configurable", {}).get("checkpoint_id")
    )
    parent = {
        "configurable": {
            "thread_id": "t",
            "checkpoint_ns": "",
            "checkpoint_id": parent_id,
        }
    }
    written = saver.put(
        parent,
        copy.deepcopy(source.checkpoint),
        copy.deepcopy(source.metadata),
        source.checkpoint["channel_versions"],
    )
    if keep_writes:
        # pending_writes is [(task_id, channel, value), ...] and the writes of a
        # paused superstep span more than one task — `charge` produced some,
        # `review` produced the `__interrupt__`. Group by task and replay each
        # separately; filing them all under one task id re-runs the others.
        by_task: dict[str, list[tuple[str, object]]] = {}
        for task_id, channel, value in source.pending_writes:
            by_task.setdefault(task_id, []).append((channel, value))
        for task_id, writes in by_task.items():
            saver.put_writes(written, writes, task_id)

    result = app.invoke(
        Command(resume="SELECT approved"), {"configurable": {"thread_id": "t"}}
    )
    reran = SIDE_EFFECTS or "no"
    print(f"  {label:<24}  charged={result['charged']}  charge re-ran: {reran}")


def durability_counts() -> None:
    print("\n  checkpoints written for one interrupted-then-resumed turn:")
    for mode in ("sync", "async", "exit"):
        tmp = tempfile.mkdtemp()
        conn = sqlite3.connect(os.path.join(tmp, "d.db"), check_same_thread=False)
        saver = SqliteSaver(conn)
        app = build(saver)
        config = {"configurable": {"thread_id": "t"}}
        app.invoke(
            {"question": "q", "sql": "", "turns": [], "charged": []},
            config,
            durability=mode,
        )
        app.invoke(Command(resume="SELECT ok"), config, durability=mode)
        count = len(list(saver.list(config)))
        conn.close()
        shutil.rmtree(tmp)
        print(f"    durability={mode:<7} {count:>2} checkpoints")


def main() -> None:
    tmp = tempfile.mkdtemp()
    conn = sqlite3.connect(os.path.join(tmp, "session.db"), check_same_thread=False)
    saver = SqliteSaver(conn)
    app = build(saver)
    config = {"configurable": {"thread_id": "t"}}

    app.invoke(
        {"question": "sales by region", "sql": "", "turns": [], "charged": []}, config
    )
    paused = saver.get_tuple(config)

    print(f"  paused at         {app.get_state(config).next}")
    print(f"  side effects      {SIDE_EFFECTS}")
    print(
        f"  channel_values    {', '.join(sorted(paused.checkpoint['channel_values']))}"
    )
    # Sorted for a stable print. Real order varies run to run — the tasks of a
    # superstep finish in whatever order they finish in.
    channels = sorted(c for _, c, _ in paused.pending_writes)
    print(f"  pending_writes    {', '.join(channels)}")
    print("\n  restore the pause into an empty saver, then resume:")
    restore_and_resume(paused, "with pending writes", True)
    restore_and_resume(paused, "without pending writes", False)

    conn.close()
    shutil.rmtree(tmp)
    durability_counts()


if __name__ == "__main__":
    main()
