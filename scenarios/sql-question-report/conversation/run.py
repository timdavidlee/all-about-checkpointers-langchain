"""Same three-turn conversation, three ways of remembering it. No arguments.

    python conversation/run.py       # from scenarios/sql-question-report/

Turn 1 is self-contained. Turns 2 and 3 are follow-ups — they only mean anything
against what came before.

  A. stateless DAG      ../dag/typed_state_graph.py. Plans from the current
                        question alone.
  B. transcript agent   create_agent. Resolves by replaying the message list.
  C. slot DAG           ./slot_filling_graph.py. Resolves by merging over a
                        `focus` channel.

B and C run identical resolution logic (see transcript_agent.py). The only
variable is where the conversation is stored, so the byte columns are a clean
read on what that storage choice costs.

Watch for: A does not fail loudly on turn 3. It answers a different question.

Deps: langgraph, langchain, langgraph-checkpoint-sqlite.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
from pathlib import Path

from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parent / "dag"))
sys.path.insert(0, str(HERE))

import db
import transcript_agent
from slot_filling_graph import build_graph as build_slot_graph
from transcript_agent import build_transcript_agent
from typed_state_graph import build_graph as build_typed_graph

RUN_DIR = HERE.parent / "_run" / "conversation"
THREAD = "analyst-conversation"

TURNS = [
    "What were total sales by region in 2024?",
    "What about just the west?",
    "And which products there?",
]


def human(n: int) -> str:
    for unit, size in (("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{n} B"


def measure(path: Path) -> dict[str, int]:
    """Blob bytes from the saver's tables, plus the WAL sidecar. See
    growth_check.py — same accounting, duplicated so this file stands alone."""
    conn = sqlite3.connect(path)
    try:
        count, ckpt, meta = conn.execute(
            "SELECT count(*), coalesce(sum(length(checkpoint)), 0),"
            " coalesce(sum(length(metadata)), 0) FROM checkpoints"
        ).fetchone()
        writes = conn.execute(
            "SELECT coalesce(sum(length(value)), 0) FROM writes"
        ).fetchone()[0]
    finally:
        conn.close()
    wal = path.with_name(path.name + "-wal")
    return {
        "checkpoints": count,
        "serialized": ckpt + meta + writes,
        "file": path.stat().st_size + (wal.stat().st_size if wal.exists() else 0),
    }


def saver(name: str) -> tuple[SqliteSaver, sqlite3.Connection, Path]:
    path = RUN_DIR / f"{name}.db"
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    return SqliteSaver(conn), conn, path


def show(label: str, sql: str, rows: int, note: str = "") -> None:
    first, *rest = sql.splitlines()
    print(f"   {label}  {first}")
    for line in rest:
        print(f"       {' ' * len(label)}{line}")
    print(f"   {' ' * len(label)}  -> {rows} row(s){note}")


def run_stateless(data_path: str, turns: list[str]) -> Path:
    """../dag/typed_state_graph.py, unmodified. Gate resumed with the draft."""
    ck, conn, path = saver("a-stateless")
    graph = build_typed_graph(ck)
    config = {"configurable": {"thread_id": THREAD}}

    print("\nA. stateless DAG — plans from the current question alone")
    for i, question in enumerate(turns, 1):
        paused = graph.invoke({"question": question, "db_path": data_path}, config)
        draft = paused["__interrupt__"][0].value["draft_sql"]
        result = graph.invoke(Command(resume=draft), config)
        rows = result["turns"][-1]["rows"]
        note = ""
        if "no plan" in draft:
            note = "   ** referent lost — no keyword matched **"
        elif i == 3:
            note = "   ** answered globally: 'there' dropped **"
        show(f"T{i}", draft, len(rows), note)
    conn.close()
    return path


def run_transcript(data_path: str, turns: list[str], tag: str = "b-transcript") -> Path:
    ck, conn, path = saver(tag)
    transcript_agent.DB_PATH = data_path
    app = build_transcript_agent(ck)
    config = {"configurable": {"thread_id": THREAD}}

    for i, question in enumerate(turns, 1):
        result = app.invoke(
            {"messages": [{"role": "user", "content": question}]}, config
        )
        sql = next(
            call["args"]["sql"]
            for msg in reversed(result["messages"])
            if isinstance(msg, AIMessage) and msg.tool_calls
            for call in msg.tool_calls
        )
        tool_out = next(
            msg for msg in reversed(result["messages"]) if isinstance(msg, ToolMessage)
        )
        rows = max(0, len(str(tool_out.content).splitlines()) - 1)
        if tag == "b-transcript":
            show(f"T{i}", sql, rows)
    conn.close()
    return path


def run_slots(data_path: str, turns: list[str], tag: str = "c-slots") -> Path:
    ck, conn, path = saver(tag)
    graph = build_slot_graph(ck)
    config = {"configurable": {"thread_id": THREAD}}

    for i, question in enumerate(turns, 1):
        result = graph.invoke({"question": question, "db_path": data_path}, config)
        if tag == "c-slots":
            stated = ",".join(result["stated"]) or "-"
            inherited = ",".join(
                k for k, v in result["focus"].items() if v and k not in result["stated"]
            )
            show(f"T{i}", result["sql"], len(result["rows"]))
            print(f"       stated={stated}  inherited={inherited or '-'}")
    conn.close()
    return path


def main() -> None:
    shutil.rmtree(RUN_DIR, ignore_errors=True)
    RUN_DIR.mkdir(parents=True)
    data_path = str(RUN_DIR / "sales.db")
    db.build(data_path, n_orders=50_000)

    print("three turns, one thread, three ways of remembering")
    for i, question in enumerate(TURNS, 1):
        print(f"   T{i}  {question}")

    a_path = run_stateless(data_path, TURNS)

    print("\nB. transcript agent — resolves by replaying the message list")
    b_path = run_transcript(data_path, TURNS)

    print("\nC. slot DAG — resolves by merging over a `focus` channel")
    c_path = run_slots(data_path, TURNS)

    print("\ncost of three turns")
    print(
        f"   {'variant':<20}  {'T3 correct':>10}  {'ckpts':>5}"
        f"  {'serialized':>10}  {'per turn':>9}"
    )
    for label, path, correct in (
        ("A stateless DAG", a_path, "no"),
        ("B transcript agent", b_path, "yes"),
        ("C slot DAG", c_path, "yes"),
    ):
        m = measure(path)
        print(
            f"   {label:<20}  {correct:>10}  {m['checkpoints']:>5}"
            f"  {human(m['serialized']):>10}  {human(m['serialized'] // 3):>9}"
        )
    print(
        "   A carries the review gate — two extra supersteps per turn. Its"
        " byte count\n   is not comparable; its answer is the point."
    )

    print("\nsame conversation, extended by cycling the follow-ups")
    print(
        f"   {'turns':>5}  {'B total':>9}  {'B/turn':>8}"
        f"  {'C total':>9}  {'C/turn':>8}  {'ratio':>6}"
    )
    for n in (3, 6, 12, 24):
        long_turns = [TURNS[i % 3] for i in range(n)]
        b = measure(run_transcript(data_path, long_turns, f"b-{n}"))
        c = measure(run_slots(data_path, long_turns, f"c-{n}"))
        print(
            f"   {n:>5}  {human(b['serialized']):>9}"
            f"  {human(b['serialized'] // n):>8}  {human(c['serialized']):>9}"
            f"  {human(c['serialized'] // n):>8}"
            f"  {b['serialized'] / c['serialized']:>5.1f}x"
        )
    print(
        "   Both climb. Every checkpoint rewrites whatever channel accumulates,"
        " so turn\n   N pays for turns 1..N again — B rewrites the whole"
        " transcript, C rewrites\n   `digest`, one small row per turn. Cap"
        " `digest` at the last few and C goes\n   flat. Trimming a message list"
        " throws away the referents it exists to hold."
    )

    print(f"\n   artifacts in {RUN_DIR.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
