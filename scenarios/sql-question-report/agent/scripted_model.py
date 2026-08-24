"""Deterministic chat model. Emits the same SQL the DAG variant plans.

Exists so the agent variant runs with no API key and so both variants produce
comparable checkpoint traces. A real model drops in unchanged — see
../planner.py for the swap.

Two-beat script, driven by the tail of the message list:
  - tail is a HumanMessage  -> AIMessage carrying a tool call
  - tail is a ToolMessage   -> plain AIMessage, ends the turn

Which tool comes from `planner.is_clock_question`, the same router the DAG
variant branches on. Both variants pick identically, so the two checkpoint
traces stay comparable.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from planner import is_clock_question, plan_sql


class ScriptedSQLModel(BaseChatModel):
    """Minimal BaseChatModel. Tool binding is a no-op — the script is fixed."""

    @property
    def _llm_type(self) -> str:
        return "scripted-sql"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedSQLModel:
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        tail = messages[-1]

        if isinstance(tail, ToolMessage):
            reply = AIMessage(content=f"Answer: {tail.content}")
        else:
            question = str(
                next(
                    (
                        m.content
                        for m in reversed(messages)
                        if isinstance(m, HumanMessage)
                    ),
                    "",
                )
            )
            if is_clock_question(question):
                name, args = "get_time", {}
            else:
                name, args = "run_sql", {"sql": plan_sql(question)}
            reply = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": name,
                        "args": args,
                        "id": f"call_{len(messages)}",
                        "type": "tool_call",
                    }
                ],
            )

        return ChatResult(generations=[ChatGeneration(message=reply)])
