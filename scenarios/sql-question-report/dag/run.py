"""Driver for the DAG variant. No arguments.

    python dag/run.py            # from scenarios/sql-question-report/

Watch four things in the output:
  1. Each question is a separate invoke on the SAME thread. `turns` grows only
     because the checkpointer restored it.
  2. Every invoke stops at an interrupt. The draft SQL is already durable at
     that point — kill the process here and the resume still works.
  3. Question 2 is resumed with EDITED SQL. The checkpoint records what ran, not
     what was drafted.
  4. Turn 4 asks the clock instead of the database. Different tool, different
     data shape, no approval gate — it routes around `review` entirely and
     writes a shorter checkpoint run. Its JSON response lands in a channel as a
     dict, types intact.
  5. The report is a graph turn like any other, and the checkpoint history
     underneath it is replayable.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import db
from typed_state_graph import REPORT_SENTINEL, build_graph

RUN_DIR = HERE.parent / "_run"
THREAD_ID = "analyst-session-1"

QUESTIONS = [
    "What were total sales by region in 2024?",
    "Which product earned the most revenue?",
    "How many orders shipped late?",
    "What's today's date and time zone?",
]

# Human edits question 2's SQL at the approval gate: adds a tie-breaker so the
# result is stable. Demonstrates that the approved SQL, not the drafted SQL, is
# what lands in the checkpoint.
EDITS = {
    1: (
        "SELECT product, ROUND(SUM(amount), 2) AS revenue\n"
        "FROM orders GROUP BY product ORDER BY revenue DESC, product ASC LIMIT 1"
    )
}


def banner(text: str) -> None:
    print(f"\n{'─' * 62}\n{text}\n{'─' * 62}")


def main() -> None:
    shutil.rmtree(RUN_DIR, ignore_errors=True)
    RUN_DIR.mkdir(parents=True)

    data_path = str(RUN_DIR / "sales.db")
    db.build(data_path)

    conn = sqlite3.connect(RUN_DIR / "dag-checkpoints.db", check_same_thread=False)
    checkpointer = SqliteSaver(conn)
    graph = build_graph(checkpointer)
    config = {"configurable": {"thread_id": THREAD_ID}}

    for i, question in enumerate(QUESTIONS):
        banner(f"TURN {i + 1}  {question}")

        result = graph.invoke(
            {"question": question, "db_path": data_path}, config
        )

        # Clock turns finish in one invoke. No interrupt to resume from — the
        # router sent them to `clock`, which has an edge straight to END.
        if "__interrupt__" not in result:
            turn = result["turns"][-1]
            print("  no approval gate — the lookup takes no arguments")
            print(f"  JSON response, {len(turn['payload'])} keys, held as a dict:")
            for key in ("timezone", "datetime", "dst", "dst_from", "unixtime"):
                value = result["clock"][key]
                print(f"      {key:<12} {value!s:<34} {type(value).__name__}")
            continue

        pause = result["__interrupt__"][0].value
        print("  paused at review gate, draft SQL:")
        for line in pause["draft_sql"].splitlines():
            print(f"      {line}")

        snapshot = graph.get_state(config)
        print(f"  next node while paused: {snapshot.next}")
        print(f"  turns durable so far:   {len(snapshot.values.get('turns', []))}")

        approved = EDITS.get(i, pause["draft_sql"])
        if i in EDITS:
            print("  human EDITS the SQL before approving")

        result = graph.invoke(Command(resume=approved), config)
        turn = result["turns"][-1]
        print(f"  executed, {len(turn['rows'])} row(s): {turn['rows']}")

    banner("REPORT TURN")
    result = graph.invoke(
        {"question": REPORT_SENTINEL, "db_path": data_path}, config
    )
    print(result["report"])

    banner("CHECKPOINT HISTORY (newest first)")
    history = list(graph.get_state_history(config))
    print(f"  {len(history)} checkpoints on thread '{THREAD_ID}'")
    for snap in history[:8]:
        step = snap.metadata.get("step")
        source = snap.metadata.get("source")
        nxt = snap.next or ("<end>",)
        turns = len(snap.values.get("turns", []))
        print(
            f"    step {step!s:>3}  {source:<6}  next={','.join(nxt):<8} "
            f"turns={turns}  id={snap.config['configurable']['checkpoint_id'][-8:]}"
        )
    print(f"    ... {max(0, len(history) - 8)} older checkpoints not shown")

    print(f"\n  checkpoints persisted at {RUN_DIR / 'dag-checkpoints.db'}")
    conn.close()


if __name__ == "__main__":
    main()
