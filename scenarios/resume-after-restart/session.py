"""One process, one session. Everything it knows, it read off disk.

    python session.py <thread-id> "<question>"

Called several times by run.py, as separate processes. That separation is the
whole scenario — in a single process a checkpointer is indistinguishable from a
local variable. Here session 2 shares exactly two things with session 1: a
sqlite path and a thread id. No pickled state, no warm object, no shared memory.

Session 1 asks a question and gets rows back. Session 2 asks a follow-up *about
those rows* — a question with a pronoun and no antecedent in its own text. The
antecedent is in the checkpoint. That is the only place it could be.

The graph is rebuilt from scratch on every start, because a graph is code. Only
the state is data, and only the state is restored.

Deps: langgraph, langgraph-checkpoint-sqlite. Verified against langgraph 1.2.11,
langchain-core 1.6.0.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from typing import Annotated, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

HERE = Path(__file__).resolve().parent
DB_PATH = HERE / "_run" / "session.db"

# The result set. Stands in for a warehouse query — fixed so every run of this
# scenario produces the same numbers, and so no network is involved.
SHIPMENTS = [
    ["west", 412],
    ["northeast", 356],
    ["south", 298],
    ["midwest", 187],
]

# A follow-up is a question whose subject sits outside its own text. Detecting
# one on pronouns is crude and enough: what matters is that resolving it needs
# the earlier turn, and the earlier turn is only on disk.
PRONOUNS = {"those", "these", "that", "them", "it"}


class State(TypedDict, total=False):
    # Transcript. Reducer channel — session 2 appends to what session 1 left.
    messages: Annotated[list[AnyMessage], add_messages]
    # Last result set, held apart from the prose that described it. Overwrite
    # channel: a new lookup replaces it, a follow-up leaves it alone.
    rows: list[list]
    turns: int


def is_follow_up(question: str) -> bool:
    return bool(PRONOUNS & set(question.lower().replace("?", "").split()))


def respond(question: str, rows: list[list]) -> tuple[str, list[list] | None]:
    """Model stand-in. Deterministic, offline, no API key.

    Two branches, and only one of them reads state. Second element of the return
    is the new result set, or None to leave the channel untouched.

    The script answers one follow-up — "lowest". A real model would parse the
    sentence; the point here is where the numbers come from, not how the
    sentence gets read.
    """
    if not is_follow_up(question):
        rows = [list(row) for row in SHIPMENTS]  # the "query"
        total = sum(count for _, count in rows)
        detail = ", ".join(f"{region} {count}" for region, count in rows)
        return f"{total:,} orders across {len(rows)} regions: {detail}.", rows

    if not rows:
        # Cold thread. Same code, same question, no restored rows to point at.
        cold = "No earlier result on this thread. Nothing for the pronoun to name."
        return cold, None

    region, count = min(rows, key=lambda row: row[1])
    total = sum(c for _, c in rows)
    return f"{region}, {count} orders — {count / total:.0%} of the {total:,}.", None


def answer(state: State) -> dict:
    """Answer the last question. Reads rows the node never received as input.

    `state["rows"]` is whatever the checkpointer restored. Cold session: absent,
    and the follow-up branch has nothing to name. Resumed session: four rows,
    and the same branch resolves. Same code, different answer, decided entirely
    by what was on disk.
    """
    question = str(state["messages"][-1].content)
    text, rows = respond(question, state.get("rows", []))

    update: dict = {
        "messages": [AIMessage(text)],
        "turns": state.get("turns", 0) + 1,
    }
    if rows is not None:
        update["rows"] = rows
    return update


def build_graph(checkpointer):
    g = StateGraph(State)
    g.add_node("answer", answer)
    g.add_edge(START, "answer")
    g.add_edge("answer", END)
    return g.compile(checkpointer=checkpointer)


def count_checkpoints(conn: sqlite3.Connection, thread_id: str) -> int:
    try:
        row = conn.execute(
            "SELECT count(*) FROM checkpoints WHERE thread_id = ?", (thread_id,)
        ).fetchone()
    except sqlite3.OperationalError:
        return 0  # table does not exist yet — nothing has ever been written
    return row[0]


def format_rows(rows: list[list]) -> str:
    return ", ".join(f"{region} {count}" for region, count in rows)


def print_restored(values: dict) -> None:
    """What came off disk, before the graph runs."""
    for message in values.get("messages", []):
        kind = "human" if isinstance(message, HumanMessage) else "ai"
        print(f"           {kind:<6} {message.content}")
    rows = values.get("rows", [])
    if rows:
        print(f"           rows   {format_rows(rows)}")


def print_result(values: dict) -> None:
    """What the turn produced. Rows shown as rows, not as the sentence about them.

    Session 1 prints the result set it just built. Session 2 prints the same four
    rows unchanged — `rows` is an overwrite channel and the follow-up did not
    write it, so what shows here is what came off disk.
    """
    print(f'  answered "{values["messages"][-1].content}"')
    rows = values.get("rows", [])
    if rows:
        print(f"  rows     {format_rows(rows)}   ({len(rows)} rows in state)")


def main() -> None:
    thread_id, question = sys.argv[1], sys.argv[2]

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
        print_restored(before.values)

    print(f'  asking   "{question}"')
    result = graph.invoke({"messages": [HumanMessage(question)]}, config)
    print_result(result)

    after = graph.get_state(config)
    print(
        f"  now      {result['turns']} turn(s),"
        f" {len(result['messages'])} messages,"
        f" {count_checkpoints(conn, thread_id)} checkpoints,"
        f" last id ...{after.config['configurable']['checkpoint_id'][-8:]}"
    )

    conn.close()
    print("  process exits — nothing survives but the file")


if __name__ == "__main__":
    main()
