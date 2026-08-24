"""create_agent variant. Same questions, same DB, same checkpointer.

Difference that matters: you do not declare a state schema. `create_agent`
persists `AgentState` — a `messages` list under an `add_messages` reducer. Every
question, tool call, and tool result becomes a message, and the message list IS
the durable record. The DAG variant's typed `turns` channel has no counterpart.

Approval is `HumanInTheLoopMiddleware`, not a hand-written node. It calls the
same `interrupt()` underneath and checkpoints at the same point.

Deps: langchain, langgraph-checkpoint-sqlite. Verified against langchain 1.3.16.
"""

from __future__ import annotations

import sys
from pathlib import Path

from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import clock
import db
from scripted_model import ScriptedSQLModel

# The tool needs a database. An agent tool takes only model-supplied args, so the
# path is module state rather than a graph channel — one concrete cost of not
# owning the state schema.
DB_PATH: str = ""


@tool
def run_sql(sql: str) -> str:
    """Run a read-only SQL query against the orders table."""
    columns, rows = db.query(DB_PATH, sql)
    header = " | ".join(columns)
    body = "\n".join(" | ".join(str(v) for v in row) for row in rows)
    return f"{header}\n{body}"


@tool
def get_time() -> dict:
    """Look up the current date, time, and time zone."""
    # Returns a dict, not a string. LangChain `json.dumps` any non-str tool
    # return before it becomes `ToolMessage.content` — so what reaches the
    # checkpoint is the *text* of the JSON. The DAG variant holds the same
    # response as a live dict in a channel. Grep the two samples for `"dst"`:
    # here it is inside a string, there it is a msgpack map key.
    return clock.now()


def build_agent(checkpointer):
    return create_agent(
        ScriptedSQLModel(),
        tools=[run_sql, get_time],
        system_prompt=(
            "Answer questions about the orders table using run_sql. "
            "Use get_time for the current date or time zone."
        ),
        middleware=[
            # `get_time` is absent from interrupt_on, so it runs unapproved —
            # the same short path the DAG variant takes by routing around
            # `review`. Fewer supersteps, fewer checkpoints for that turn.
            HumanInTheLoopMiddleware(
                interrupt_on={
                    "run_sql": {"allowed_decisions": ["approve", "edit"]}
                }
            )
        ],
        checkpointer=checkpointer,
    )


def format_report(messages) -> str:
    """Rebuild the report from the message list.

    The DAG variant reads a typed `turns` channel. Here the same information has
    to be recovered by pairing tool calls with their results — the shape the
    checkpointer actually persisted.
    """
    calls: dict[str, tuple[str, dict]] = {}
    turns: list[tuple[str, dict, str]] = []
    for msg in messages:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls:
                calls[call["id"]] = (call["name"], call["args"])
        elif isinstance(msg, ToolMessage) and msg.tool_call_id in calls:
            name, args = calls[msg.tool_call_id]
            turns.append((name, args, str(msg.content)))

    questions = [m.content for m in messages if m.type == "human"]

    out = ["=" * 62, "SALES QUESTION REPORT", "=" * 62, ""]
    for i, (name, args, result) in enumerate(turns):
        out.append(f"[{i + 1}] {questions[i] if i < len(questions) else '?'}")
        out.append("")
        invocation = args["sql"] if name == "run_sql" else f"{name}()"
        for line in invocation.splitlines():
            out.append(f"    | {line}")
        out.append("")
        # `result` is a str either way. The JSON turn has to be re-parsed to get
        # its types back — the DAG variant never lost them. Printed raw here so
        # the loss is visible rather than papered over.
        for line in result.splitlines():
            out.append(f"    {line}")
        out.append("")
    out.append("=" * 62)
    out.append(f"{len(turns)} question(s) answered.")
    return "\n".join(out)
