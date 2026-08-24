"""The same reference resolution, sourced from the transcript instead of slots.

`../agent/scripted_model.py` reads only the latest human message, which is fine
for three independent questions and useless for follow-ups. A real model would
resolve "what about just the west?" by reading the conversation above it. This
model does exactly that, deterministically: replay every human message in order,
merge the slots each one states, build SQL from the result.

Same merge function as ./slot_filling_graph.py. That is deliberate — holding
the resolution logic identical leaves one variable between the two variants,
where the conversational memory lives. The bytes are the answer.

No approval middleware here. The gate is orthogonal to conversation and costs
supersteps, which would muddy the byte comparison.

Deps: langchain, langgraph-checkpoint-sqlite. Verified against langchain 1.3.16.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import db
from slot_filling_graph import BASE_FOCUS, build_sql, read_slots

DB_PATH: str = ""


@tool
def run_sql(sql: str) -> str:
    """Run a read-only SQL query against the orders table."""
    columns, rows = db.query(DB_PATH, sql)
    header = " | ".join(columns)
    body = "\n".join(" | ".join(str(v) for v in row) for row in rows)
    return f"{header}\n{body}"


def focus_from_transcript(messages) -> dict:
    """Fold every human turn, oldest first. The transcript IS the slot table.

    Costs a full replay per call. The slot variant reads one channel.
    """
    focus = dict(BASE_FOCUS)
    for msg in messages:
        if isinstance(msg, HumanMessage):
            focus = {**focus, **read_slots(str(msg.content))}
    return focus


class TranscriptSQLModel(BaseChatModel):
    @property
    def _llm_type(self) -> str:
        return "transcript-sql"

    def bind_tools(self, tools: Any, **kwargs: Any) -> TranscriptSQLModel:
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        tail = messages[-1]
        if isinstance(tail, ToolMessage):
            reply = AIMessage(content=f"Answer: {tail.content}")
        else:
            reply = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "run_sql",
                        "args": {"sql": build_sql(focus_from_transcript(messages))},
                        "id": f"call_{len(messages)}",
                        "type": "tool_call",
                    }
                ],
            )
        return ChatResult(generations=[ChatGeneration(message=reply)])


def build_transcript_agent(checkpointer):
    return create_agent(
        TranscriptSQLModel(),
        tools=[run_sql],
        system_prompt="Answer questions about the orders table using run_sql.",
        checkpointer=checkpointer,
    )
