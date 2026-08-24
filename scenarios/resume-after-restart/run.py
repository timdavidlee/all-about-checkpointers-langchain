"""A question, then a follow-up about its answer, in a different process. No args.

    python run.py                    # from scenarios/resume-after-restart/

Every session below is a real subprocess. Between them nothing survives in
memory — the interpreter is gone before the next one starts.

Session 1 asks a question and gets four rows back. Session 2 asks "which of
those was lowest?" — a question that names nothing on its own. Whatever answers
it came off disk.

ACT 1, shared storage. Session 2 opens the same sqlite file and finds the thread
already in it. Then a control: same file, same follow-up, different thread id.
It resolves to nothing. The file holds state; the thread id decides whose.

ACT 2, serialized handoff. Session 1 writes to sqlite as usual. `export_checkpoint`
pulls the latest checkpoint out and re-serializes it to a portable msgpack
envelope. `import_session` never opens the database — it builds an empty
`InMemorySaver`, `put`s the loaded checkpoint into it, and answers the follow-up
from there.

Act 1 shares storage. Act 2 moves the checkpoint itself, across processes and
across saver backends.

Watch the checkpoint ids. Both acts resume on the exact id session 1 signed off
with.

Deps: langgraph, langgraph-checkpoint-sqlite.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUN_DIR = HERE / "_run"
DB_PATH = RUN_DIR / "session.db"

THREAD = "q3-shipments"
OTHER_THREAD = "someone-elses-thread"
HANDOFF_THREAD = "handoff-shipments"

QUESTION = "how many orders shipped by region last quarter?"
FOLLOW_UP = "which of those was lowest?"


def banner(text: str) -> None:
    # flush: subprocesses write to this same fd. Without it the parent's
    # buffered output lands after every child's, and the transcript reorders.
    print(f"\n{'─' * 62}\n{text}\n{'─' * 62}", flush=True)


def spawn(script: str, *args: str) -> None:
    """One process. Fresh interpreter, fresh graph, fresh saver."""
    subprocess.run([sys.executable, str(HERE / script), *args], check=True)


def session(thread_id: str, question: str) -> None:
    spawn("session.py", thread_id, question)


def main() -> None:
    shutil.rmtree(RUN_DIR, ignore_errors=True)

    banner("ACT 1 — SESSION 1, cold start, one question, rows back, then exit")
    session(THREAD, QUESTION)

    banner("ACT 1 — SESSION 2, new process, same thread, follow-up")
    session(THREAD, FOLLOW_UP)

    banner("ACT 1 — CONTROL, new process, same file, same follow-up, cold thread")
    session(OTHER_THREAD, FOLLOW_UP)

    banner("ACT 1 — WHAT IS IN THE FILE")
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute(
        "SELECT thread_id, count(*) FROM checkpoints GROUP BY thread_id"
        " ORDER BY thread_id"
    ).fetchall()
    conn.close()
    for thread_id, count in rows:
        print(f"  {thread_id:<22} {count:>3} checkpoints")
    print(f"  {'':22} {DB_PATH.stat().st_size / 1024:>6.1f} KB on disk")
    print(
        "\n  Same question, same code, two threads. One resolves the pronoun,"
        " one\n  cannot. Restoring a session is reading the last checkpoint for"
        " a thread\n  id — there is no session object anywhere."
    )

    banner("ACT 2 — serialized handoff, session 1 writes to sqlite")
    session(HANDOFF_THREAD, QUESTION)

    banner("ACT 2 — export the checkpoint out of the database")
    spawn("export_checkpoint.py", HANDOFF_THREAD)

    banner("ACT 2 — load it into an empty InMemorySaver and ask the follow-up")
    spawn("import_session.py", FOLLOW_UP)


if __name__ == "__main__":
    main()
