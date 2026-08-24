"""What actually grows a checkpoint: table size, result size, or turn count.

    python growth_check.py           # from scenarios/sql-question-report/

Reuses dag/typed_state_graph.py unmodified. The review gate returns its resume
value as the SQL to execute, so any probe query can be pushed through the graph
without touching the planner — the same mechanism the drivers use to demonstrate
"approved value, not drafted value".

Three probes:

  A. Table 1k -> 50k rows, one aggregate query each. Checkpoint size holds flat.
     Rows the query scans never enter state, so the checkpointer never sees them.

  B. One 50k table, four questions an analyst would type. "top 100 orders" and
     "show me the top 10,000" differ by two characters and three orders of
     magnitude in stored bytes. `execute` returns rows into a channel; that is
     the moment they become durable.

  C. The 10,000-row ask, three times on one thread. Growth is worse than 3x:
     `turns` accumulates under its reducer, `rows` still holds the latest
     result, and every superstep writes a full copy of every live channel.

Artifacts go to `_run/growth/`. Gitignored, rebuilt each run.

Deps: langgraph, langgraph-checkpoint-sqlite. Verified against langgraph 1.2.11.
"""

from __future__ import annotations

import shutil
import sqlite3
import sys
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "dag"))

import db
from typed_state_graph import build_graph

RUN_DIR = HERE / "_run" / "growth"

AGGREGATE = (
    "SELECT region, ROUND(SUM(amount), 2) AS total\n"
    "FROM orders GROUP BY region ORDER BY total DESC"
)


def human(n: int) -> str:
    """Bytes, three significant-ish digits. Tables read badly in raw bytes."""
    for unit, size in (("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            return f"{n / size:.1f} {unit}"
    return f"{n} B"


def measure(path: Path) -> dict[str, int]:
    """Read the saver's own tables. Blob bytes, not page-aligned file bytes.

    Two numbers, and they disagree on purpose. `serialized` is what the
    checkpointer wrote; `file` is what it costs on disk, rounded up to sqlite
    pages.

    The saver runs `journal_mode=WAL`, so while a writer connection is open the
    newest bytes sit in the `-wal` sidecar, not the main file. Count both or the
    file column reads absurdly low mid-thread.
    """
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


def turn(graph, config, question: str, sql: str, data_path: str) -> int:
    """One full question turn: draft, pause, approve `sql`, execute, record."""
    graph.invoke({"question": question, "db_path": data_path}, config)
    result = graph.invoke(Command(resume=sql), config)
    return len(result["turns"][-1]["rows"])


def fresh_graph(name: str):
    """New checkpoint file per probe, so measurements do not pool."""
    path = RUN_DIR / f"{name}.db"
    path.unlink(missing_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    return build_graph(SqliteSaver(conn)), conn, path


def probe_a() -> None:
    print("\nA. table size grows, query stays an aggregate")
    print(
        f"   {'table rows':>10}  {'data db':>9}  {'result':>7}"
        f"  {'ckpts':>5}  {'serialized':>10}  {'ckpt db':>9}"
    )
    for n in (1_000, 10_000, 50_000):
        data_path = RUN_DIR / f"orders-{n}.db"
        db.build(str(data_path), n_orders=n)
        graph, conn, ckpt_path = fresh_graph(f"a-{n}")
        rows = turn(
            graph,
            {"configurable": {"thread_id": f"a-{n}"}},
            "region totals",
            AGGREGATE,
            str(data_path),
        )
        conn.close()
        m = measure(ckpt_path)
        print(
            f"   {n:>10,}  {human(data_path.stat().st_size):>9}  {rows:>7,}"
            f"  {m['checkpoints']:>5}  {human(m['serialized']):>10}"
            f"  {human(m['file']):>9}"
        )
    print(
        "   Table grew 50x. Checkpoint payload did not move. Scanned rows are"
        " not\n   checkpointed — only what a node returns into state is."
    )


def probe_b(data_path: Path) -> None:
    """Four questions an analyst would actually type. Same table, same graph."""
    print("\nB. one 50k table, the question decides the result size")
    print(
        f"   {'question':<28}  {'rows':>6}  {'ckpts':>5}  {'serialized':>10}"
        f"  {'ckpt db':>9}  {'bytes/row':>9}"
    )
    asks = [
        ("which order was largest?", 1),
        ("top 100 orders by amount", 100),
        ("show me the top 10,000", 10_000),
        ("give me every order", 50_000),
    ]
    for question, limit in asks:
        graph, conn, ckpt_path = fresh_graph(f"b-{limit}")
        rows = turn(
            graph,
            {"configurable": {"thread_id": f"b-{limit}"}},
            question,
            f"SELECT * FROM orders ORDER BY amount DESC LIMIT {limit}",
            str(data_path),
        )
        conn.close()
        m = measure(ckpt_path)
        print(
            f"   {question:<28}  {rows:>6,}  {m['checkpoints']:>5}"
            f"  {human(m['serialized']):>10}  {human(m['file']):>9}"
            f"  {m['serialized'] / rows:>9,.0f}"
        )
    print(
        "   Same table, same graph, same checkpoint count every row. The only"
        " variable\n   is how many rows the answer carries — and 'top 100' vs"
        " 'top 10,000' is a\n   phrasing difference, not an architectural one."
    )


def probe_c(data_path: Path) -> None:
    """The 10k ask, asked three times. Nothing pruned between turns."""
    print('\nC. "show me the top 10,000" three times, one thread')
    print(
        f"   {'turn':>4}  {'rows held':>9}  {'ckpts':>5}  {'serialized':>10}"
        f"  {'ckpt db':>9}  {'vs turn 1':>9}"
    )
    graph, conn, ckpt_path = fresh_graph("c")
    config = {"configurable": {"thread_id": "c"}}
    first = None
    for i in (1, 2, 3):
        rows = turn(
            graph,
            config,
            "show me the top 10,000",
            "SELECT * FROM orders ORDER BY amount DESC LIMIT 10000",
            str(data_path),
        )
        m = measure(ckpt_path)
        first = first or m["serialized"]
        print(
            f"   {i:>4}  {rows * i:>9,}  {m['checkpoints']:>5}"
            f"  {human(m['serialized']):>10}  {human(m['file']):>9}"
            f"  {m['serialized'] / first:>8.1f}x"
        )
    conn.close()
    print(
        "   Three turns, far more than three times the bytes. `turns`"
        " accumulates under\n   its reducer and every superstep writes a full"
        " copy of every live channel."
    )


def main() -> None:
    shutil.rmtree(RUN_DIR, ignore_errors=True)
    RUN_DIR.mkdir(parents=True)

    probe_a()
    big = RUN_DIR / "orders-50000.db"
    probe_b(big)
    probe_c(big)
    print(f"\n   artifacts in {RUN_DIR.relative_to(HERE)}")


if __name__ == "__main__":
    main()
