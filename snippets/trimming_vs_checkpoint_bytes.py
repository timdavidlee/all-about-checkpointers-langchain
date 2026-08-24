"""Where trimming happens decides whether the checkpointer stores less.

Same agent, same eight turns, same tool payloads. Three builds:

  none        no context management
  call-time   ContextEditingMiddleware -> edits a copy inside wrap_model_call
  state-write SummarizationMiddleware  -> returns RemoveMessage(REMOVE_ALL) +
              summary + tail from before_model

Look at: `prompt msgs` is what the model saw on the last call, `state msgs` is
what the latest checkpoint holds. Call-time trimming moves the first and not the
second — its `serialized` bytes match the untrimmed run to within run-to-run
noise. State-writing compaction moves both, but `peak msgs` (the largest list
any checkpoint in the thread still holds) stays high and the bytes barely
follow: old checkpoints are immutable, so compaction bends the growth curve
forward from the turn it fires, it does not reclaim what is already written.

Deps: langchain, langgraph, langgraph-checkpoint-sqlite. Verified against
langchain 1.3.16, langgraph 1.2.11, langgraph-checkpoint 4.2.0,
langgraph-checkpoint-sqlite 3.1.1, Python 3.14.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import (
    ClearToolUsesEdit,
    ContextEditingMiddleware,
    SummarizationMiddleware,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.sqlite import SqliteSaver

TURNS = 8
ROWS = 40
TRIGGER = 2500  # tokens, same threshold for both middlewares


@tool
def fetch_rows(region: str) -> str:
    """Return recent orders for a region."""
    header = "id,product,region,amount,order_date,customer"
    body = "\n".join(
        f"{i},widget-alpha,{region},{1000 + i}.55,2024-06-01,acme industrial supply co"
        for i in range(ROWS)
    )
    return f"{header}\n{body}"


class ScriptedAgentModel(BaseChatModel):
    """Two-beat script. Human tail -> tool call. Tool tail -> final answer."""

    @property
    def _llm_type(self) -> str:
        return "scripted-agent"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedAgentModel:
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        tail = messages[-1]
        if isinstance(tail, ToolMessage):
            first_row = str(tail.content).splitlines()[1]
            reply = AIMessage(content=f"Top order: {first_row}")
        else:
            reply = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "fetch_rows",
                        "args": {"region": "west"},
                        "id": f"call_{len(messages)}",
                        "type": "tool_call",
                    }
                ],
            )
        # Recorded so the run can report what the model actually received.
        self.metadata["prompt_len"] = len(messages)
        return ChatResult(generations=[ChatGeneration(message=reply)])


class ScriptedSummarizer(BaseChatModel):
    """Stands in for the summary model. Never sees the agent's tools."""

    @property
    def _llm_type(self) -> str:
        return "scripted-summarizer"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        reply = AIMessage(content="Analyst asked for west-region orders several times.")
        return ChatResult(generations=[ChatGeneration(message=reply)])


def middleware_for(mode: str) -> list:
    if mode == "call-time":
        # Edits a deepcopy inside wrap_model_call. State is never written.
        return [
            ContextEditingMiddleware(
                edits=[ClearToolUsesEdit(trigger=TRIGGER, keep=1, clear_at_least=0)]
            )
        ]
    if mode == "state-write":
        # before_model returns RemoveMessage(REMOVE_ALL_MESSAGES) + replacement.
        return [
            SummarizationMiddleware(
                model=ScriptedSummarizer(),
                trigger=("tokens", TRIGGER),
                keep=("messages", 4),
            )
        ]
    return []


def stored_bytes(path: str) -> int:
    """Blob bytes the saver wrote, not page-aligned file bytes."""
    conn = sqlite3.connect(path)
    try:
        ckpt, meta = conn.execute(
            "SELECT coalesce(sum(length(checkpoint)), 0),"
            " coalesce(sum(length(metadata)), 0) FROM checkpoints"
        ).fetchone()
        writes = conn.execute(
            "SELECT coalesce(sum(length(value)), 0) FROM writes"
        ).fetchone()[0]
    finally:
        conn.close()
    return ckpt + meta + writes


def measure(mode: str) -> tuple[int, int, int, int, int]:
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "checkpoints.db")
    conn = sqlite3.connect(path, check_same_thread=False)
    saver = SqliteSaver(conn)
    model = ScriptedAgentModel(metadata={"prompt_len": 0})
    app = create_agent(
        model=model,
        tools=[fetch_rows],
        middleware=middleware_for(mode),
        checkpointer=saver,
    )
    config = {"configurable": {"thread_id": "one"}}

    for turn in range(TURNS):
        app.invoke({"messages": [HumanMessage(f"turn {turn}: west orders?")]}, config)

    prompt_msgs = model.metadata["prompt_len"]
    state_msgs = len(app.get_state(config).values["messages"])
    tuples = list(saver.list(config))
    peak_msgs = max(
        len(t.checkpoint["channel_values"].get("messages", [])) for t in tuples
    )
    conn.close()
    size = stored_bytes(path)
    shutil.rmtree(tmp)
    return prompt_msgs, state_msgs, peak_msgs, len(tuples), size


def main() -> None:
    print(f"  {TURNS} turns, one tool call each, {ROWS} rows per result, one thread\n")
    print(
        f"  {'mode':<13}{'prompt msgs':>13}{'state msgs':>12}{'peak msgs':>11}"
        f"{'ckpts':>7}{'serialized':>13}"
    )
    for mode in ("none", "call-time", "state-write"):
        prompt_msgs, state_msgs, peak_msgs, ckpts, size = measure(mode)
        print(
            f"  {mode:<13}{prompt_msgs:>13}{state_msgs:>12}{peak_msgs:>11}"
            f"{ckpts:>7}{size / 1024:>10.1f} KB"
        )


if __name__ == "__main__":
    main()
