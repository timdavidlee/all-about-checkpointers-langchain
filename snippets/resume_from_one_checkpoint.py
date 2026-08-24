"""What a checkpoint must carry for a thread to resume. Field by field.

Runs three turns against sqlite, then throws the history away — keeps only the
latest `CheckpointTuple`, `put`s it into an empty `InMemorySaver`, and runs a
fourth turn. That is the baseline: one tuple, four turns.

Then repeats the restore with one field removed each time.

Look at: three outcomes, not two. `FAIL` means a `KeyError` at `put` or at loop
entry — loud, immediate, safe. `OK` means the turn ran. `OK` with a wrong turn
count is the dangerous row: dropping an accumulated channel value resumes
without complaint and silently loses everything the channel held.

History is not a resume requirement. The other eleven checkpoints exist for
time travel and forking. Continuing the conversation needs the latest one.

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
from collections.abc import Callable
from typing import Annotated

from langgraph.checkpoint.base import Checkpoint, CheckpointMetadata
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

QUESTIONS = ("sales by region", "just the west", "which products")


class State(TypedDict):
    question: str
    sql: str
    turns: Annotated[list, operator.add]


def build(saver):
    def plan(state):
        return {"sql": f"SELECT ... /* {state['question']} */"}

    def execute(state):
        return {"turns": [{"q": state["question"], "sql": state["sql"], "rows": 3}]}

    graph = StateGraph(State)
    graph.add_node("plan", plan)
    graph.add_node("execute", execute)
    graph.add_edge(START, "plan")
    graph.add_edge("plan", "execute")
    graph.add_edge("execute", END)
    return graph.compile(checkpointer=saver)


Mutation = Callable[[Checkpoint, CheckpointMetadata], None]


def restore_and_continue(source, label: str, mutate: Mutation | None = None) -> None:
    """Rebuild a thread from one (possibly damaged) tuple, run a fourth turn."""
    checkpoint = copy.deepcopy(source.checkpoint)
    metadata = copy.deepcopy(source.metadata)
    if mutate is not None:
        mutate(checkpoint, metadata)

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
    config = {"configurable": {"thread_id": "t"}}

    try:
        # `new_versions` decides which channel values get stored. The whole map
        # rehydrates every channel rather than a delta.
        saver.put(parent, checkpoint, metadata, checkpoint.get("channel_versions", {}))
        result = app.invoke({"question": "and last year?", "turns": []}, config)
    except Exception as exc:  # the failure mode is the output
        print(f"  {label:<34}  FAIL  {type(exc).__name__}: {exc}")
        return

    held = len(result["turns"])
    flag = "" if held == 4 else "   ** silent loss **"
    plural = "turn" if held == 1 else "turns"
    print(f"  {label:<34}  OK    {held} {plural} after resume{flag}")


def main() -> None:
    tmp = tempfile.mkdtemp()
    conn = sqlite3.connect(os.path.join(tmp, "session.db"), check_same_thread=False)
    saver = SqliteSaver(conn)
    app = build(saver)
    config = {"configurable": {"thread_id": "t"}}

    for question in QUESTIONS:
        app.invoke({"question": question, "turns": [], "sql": ""}, config)

    latest = saver.get_tuple(config)
    history = list(saver.list(config))
    print(f"  source thread     {len(history)} checkpoints, {len(QUESTIONS)} turns")
    print(f"  keeping           1 (the latest), discarding {len(history) - 1}")
    print(f"  checkpoint keys   {', '.join(sorted(latest.checkpoint))}")
    print(
        f"  channel_values    {', '.join(sorted(latest.checkpoint['channel_values']))}"
    )
    print(f"  metadata          {dict(latest.metadata)}")
    print(f"  pending_writes    {latest.pending_writes or 'none — turn ended clean'}")
    print()

    print("  restore into an empty InMemorySaver, then run turn 4:")
    restore_and_continue(latest, "full tuple (baseline)")
    for field in ("versions_seen", "channel_versions", "updated_channels", "ts", "v"):
        restore_and_continue(
            latest, f"no checkpoint[{field!r}]", lambda c, m, f=field: c.pop(f, None)
        )
    for key in ("step", "source", "parents"):
        restore_and_continue(
            latest, f"no metadata[{key!r}]", lambda c, m, k=key: m.pop(k, None)
        )
    for channel in ("turns", "sql", "question"):
        restore_and_continue(
            latest,
            f"no channel_values[{channel!r}]",
            lambda c, m, ch=channel: c["channel_values"].pop(ch, None),
        )

    conn.close()
    shutil.rmtree(tmp)


if __name__ == "__main__":
    main()
