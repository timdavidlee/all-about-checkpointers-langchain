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


def build_agent(checkpointer):
    return create_agent(
        ScriptedSQLModel(),
        tools=[run_sql],
        system_prompt="Answer questions about the orders table using run_sql.",
        middleware=[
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
    calls: dict[str, str] = {}
    turns: list[tuple[str, str]] = []
    for msg in messages:
        if isinstance(msg, AIMessage):
            for call in msg.tool_calls:
                calls[call["id"]] = call["args"]["sql"]
        elif isinstance(msg, ToolMessage) and msg.tool_call_id in calls:
            turns.append((calls[msg.tool_call_id], str(msg.content)))

    questions = [m.content for m in messages if m.type == "human"]

    out = ["=" * 62, "SALES QUESTION REPORT", "=" * 62, ""]
    for i, (sql, result) in enumerate(turns):
        out.append(f"[{i + 1}] {questions[i] if i < len(questions) else '?'}")
        out.append("")
        for line in sql.splitlines():
            out.append(f"    | {line}")
        out.append("")
        for line in result.splitlines():
            out.append(f"    {line}")
        out.append("")
    out.append("=" * 62)
    out.append(f"{len(turns)} question(s) answered.")
    return "\n".join(out)
