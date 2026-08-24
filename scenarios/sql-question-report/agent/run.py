"""Driver for the create_agent variant. No arguments.

    python agent/run.py          # from scenarios/sql-question-report/

Same four questions, same thread, same approval gate as dag/run.py. Read the
two outputs side by side: identical SQL, identical answers, very different
checkpoint contents.

Turn 4 calls `get_time` instead of `run_sql` — a JSON tool, not a tabular one,
and not in `interrupt_on`, so it runs unapproved in a single invoke. Its dict
return is `json.dumps`'d on the way into `ToolMessage.content`. The checkpoint
stores that text. The DAG variant stores the dict.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import agent as agent_mod
import db
from agent import build_agent, format_report

RUN_DIR = HERE.parent / "_run"
THREAD_ID = "analyst-session-1"

QUESTIONS = [
    "What were total sales by region in 2024?",
    "Which product earned the most revenue?",
    "How many orders shipped late?",
    "What's today's date and time zone?",
]

# Same edit as the DAG variant, expressed as an `edit` decision on the pending
# tool call rather than a replacement return value.
EDITS = {
    1: (
        "SELECT product, ROUND(SUM(amount), 2) AS revenue\n"
        "FROM orders GROUP BY product ORDER BY revenue DESC, product ASC LIMIT 1"
    )
}


def banner(text: str) -> None:
    print(f"\n{'─' * 62}\n{text}\n{'─' * 62}")


def main() -> None:
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    checkpoint_path = RUN_DIR / "agent-checkpoints.db"
    checkpoint_path.unlink(missing_ok=True)

    data_path = str(RUN_DIR / "sales.db")
    db.build(data_path)
    agent_mod.DB_PATH = data_path

    conn = sqlite3.connect(checkpoint_path, check_same_thread=False)
    checkpointer = SqliteSaver(conn)
    app = build_agent(checkpointer)
    config = {"configurable": {"thread_id": THREAD_ID}}

    for i, question in enumerate(QUESTIONS):
        banner(f"TURN {i + 1}  {question}")

        result = app.invoke(
            {"messages": [{"role": "user", "content": question}]}, config
        )

        # `get_time` is not in interrupt_on, so this turn never pauses. One
        # invoke, model -> tools -> model, done.
        if "__interrupt__" not in result:
            content = str(result["messages"][-2].content)
            print("  no approval gate — get_time is not in interrupt_on")
            print(
                f"  tool result reached the checkpoint as {type(content).__name__}, "
                f"{len(content)} chars:"
            )
            print(f"      {content[:72]}...")
            print(f"  messages durable so far: {len(result['messages'])}")
            continue

        request = result["__interrupt__"][0].value
        pending = request["action_requests"][0]
        print(f"  paused on tool call: {pending['name']}")
        for line in pending["args"]["sql"].splitlines():
            print(f"      {line}")

        snapshot = app.get_state(config)
        print(f"  next node while paused: {snapshot.next}")
        print(f"  messages durable so far: {len(snapshot.values['messages'])}")

        if i in EDITS:
            print("  human EDITS the SQL before approving")
            decision = {
                "type": "edit",
                "edited_action": {"name": "run_sql", "args": {"sql": EDITS[i]}},
            }
        else:
            decision = {"type": "approve"}

        result = app.invoke(Command(resume={"decisions": [decision]}), config)
        print(f"  final message: {result['messages'][-1].content.splitlines()[0]}")

    banner("REPORT")
    messages = app.get_state(config).values["messages"]
    print(format_report(messages))

    banner("CHECKPOINT HISTORY (newest first)")
    history = list(app.get_state_history(config))
    print(f"  {len(history)} checkpoints on thread '{THREAD_ID}'")
    for snap in history[:8]:
        step = snap.metadata.get("step")
        source = snap.metadata.get("source")
        nxt = snap.next or ("<end>",)
        msgs = len(snap.values.get("messages", []))
        print(
            f"    step {step!s:>3}  {source:<6}  next={','.join(nxt):<10} "
            f"messages={msgs}  id={snap.config['configurable']['checkpoint_id'][-8:]}"
        )
    print(f"    ... {max(0, len(history) - 8)} older checkpoints not shown")

    print(f"\n  checkpoints persisted at {checkpoint_path}")
    conn.close()


if __name__ == "__main__":
    main()
