"""DAG variant. Explicit StateGraph, explicit state schema.

You declare the channels. Checkpointer persists exactly those channels, one
checkpoint per superstep. Compare with ../agent/agent.py, which persists a
message list instead.

Deps: langgraph, langgraph-checkpoint-sqlite. Verified against langgraph 1.2.11.
"""

from __future__ import annotations

import operator
import sys
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import clock
import db
from planner import is_clock_question, plan_sql

REPORT_SENTINEL = "__report__"


class Turn(TypedDict, total=False):
    """Two turn kinds share one accumulator, so the schema is a union.

    Cost of owning the state schema: a second data shape means widening the
    TypedDict and branching the formatter. The agent variant absorbs a new tool
    for free — everything is already a message.
    """

    kind: str  # "sql" | "clock"
    question: str
    sql: str
    columns: list[str]
    rows: list[list]
    payload: dict  # clock turns only


class State(TypedDict, total=False):
    question: str
    db_path: str
    sql: str
    columns: list[str]
    rows: list[list]
    # The API response, held as a dict. msgpack writes it as a map — ints stay
    # ints, `dst` stays a bool, `dst_from` stays None.
    clock: dict
    # Reducer channel. Survives across invocations because the checkpointer
    # restores it before the next superstep runs.
    turns: Annotated[list[Turn], operator.add]
    report: str


def route_entry(state: State) -> str:
    if state["question"] == REPORT_SENTINEL:
        return "report"
    return "clock" if is_clock_question(state["question"]) else "plan"


def plan(state: State) -> dict:
    return {"sql": plan_sql(state["question"])}


def review(state: State) -> dict:
    """Pause for a human. Everything above is already checkpointed.

    interrupt() raises out of the node. The graph commits a checkpoint holding
    the question and the drafted SQL, plus a pending write for this task. Resume
    replays the node from the top with the supplied value in hand.
    """
    approved = interrupt({"question": state["question"], "draft_sql": state["sql"]})
    return {"sql": approved}


def clock_lookup(state: State) -> dict:
    """JSON tool call. One superstep, no approval gate.

    Nothing to approve — the lookup takes no arguments and reads nothing. Short
    path on purpose: a turn that skips `review` writes fewer checkpoints, and
    the history shows it.

    Writes the response twice, deliberately. `clock` is last-write-wins, holding
    only the newest lookup; `turns` accumulates. Same dict, two retention
    policies, both visible in `channel_values`.
    """
    payload = clock.now()
    return {
        "clock": payload,
        "turns": [
            {"kind": "clock", "question": state["question"], "payload": payload}
        ],
    }


def execute(state: State) -> dict:
    columns, rows = db.query(state["db_path"], state["sql"])
    return {"columns": columns, "rows": [list(r) for r in rows]}


def record(state: State) -> dict:
    return {
        "turns": [
            {
                "kind": "sql",
                "question": state["question"],
                "sql": state["sql"],
                "columns": state["columns"],
                "rows": state["rows"],
            }
        ]
    }


def report(state: State) -> dict:
    return {"report": format_report(state.get("turns", []))}


def format_sql_turn(turn: Turn) -> list[str]:
    """Rows as a padded table. Widths from the values, which are still typed."""
    out = []
    for line in turn["sql"].splitlines():
        out.append(f"    | {line}")
    out.append("")
    widths = [
        max(len(str(c)), *(len(str(r[j])) for r in turn["rows"]))
        if turn["rows"]
        else len(str(c))
        for j, c in enumerate(turn["columns"])
    ]
    pairs = zip(turn["columns"], widths, strict=True)
    header = "  ".join(str(c).ljust(w) for c, w in pairs)
    out.append(f"    {header}")
    out.append(f"    {'-' * len(header)}")
    for r in turn["rows"]:
        out.append(
            "    " + "  ".join(str(v).ljust(w) for v, w in zip(r, widths, strict=True))
        )
    return out


def format_clock_turn(turn: Turn) -> list[str]:
    """JSON response as key/value lines.

    `type(v).__name__` is the column that matters. The payload came back out of
    the checkpoint as a dict of bool / int / str / NoneType, not as text.
    """
    payload = turn["payload"]
    out = ["    | get_time()", ""]
    width = max(len(k) for k in payload)
    for key, value in payload.items():
        out.append(f"    {key.ljust(width)}  {value!s:<34} {type(value).__name__}")
    return out


def format_report(turns: list[Turn]) -> str:
    out = ["=" * 62, "SALES QUESTION REPORT", "=" * 62, ""]
    for i, turn in enumerate(turns, 1):
        out.append(f"[{i}] {turn['question']}")
        out.append("")
        if turn.get("kind") == "clock":
            out.extend(format_clock_turn(turn))
        else:
            out.extend(format_sql_turn(turn))
        out.append("")
    out.append("=" * 62)
    out.append(f"{len(turns)} question(s) answered.")
    return "\n".join(out)


def build_graph(checkpointer):
    g = StateGraph(State)
    g.add_node("plan", plan)
    g.add_node("clock", clock_lookup)
    g.add_node("review", review)
    g.add_node("execute", execute)
    g.add_node("record", record)
    g.add_node("report", report)

    g.add_conditional_edges(
        START, route_entry, {"plan": "plan", "clock": "clock", "report": "report"}
    )
    g.add_edge("clock", END)
    g.add_edge("plan", "review")
    g.add_edge("review", "execute")
    g.add_edge("execute", "record")
    g.add_edge("record", END)
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer)
