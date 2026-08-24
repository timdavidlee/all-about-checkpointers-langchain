"""One turn, then a second session continues it. Two ways. No arguments.

    python run.py                    # from scenarios/resume-after-restart/

Every session below is a real subprocess. Between them nothing survives in
memory — the interpreter is gone before the next one starts.

ACT 1, shared storage. Session 2 opens the same sqlite file and finds the thread
already in it. Then a control: same file, different thread id, restores nothing.
The file holds state; the thread id decides whose.

ACT 2, serialized handoff. Session 1 writes to sqlite as usual. `export_checkpoint`
pulls the latest checkpoint out and re-serializes it to a portable JSON envelope.
`import_session` never opens the database — it builds an empty `InMemorySaver`,
`put`s the loaded checkpoint into it, and continues the thread from there.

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

THREAD = "migration-notes"
OTHER_THREAD = "someone-elses-notes"
HANDOFF_THREAD = "handoff-notes"


def banner(text: str) -> None:
    # flush: subprocesses write to this same fd. Without it the parent's
    # buffered output lands after every child's, and the transcript reorders.
    print(f"\n{'─' * 62}\n{text}\n{'─' * 62}", flush=True)


def spawn(script: str, *args: str) -> None:
    """One process. Fresh interpreter, fresh graph, fresh saver."""
    subprocess.run([sys.executable, str(HERE / script), *args], check=True)


def session(thread_id: str, message: str) -> None:
    spawn("session.py", thread_id, message)


def main() -> None:
    shutil.rmtree(RUN_DIR, ignore_errors=True)

    banner("ACT 1 — SESSION 1, cold start, one turn, then exit")
    session(THREAD, "drafted the migration plan")

    banner("ACT 1 — SESSION 2, new process, same thread, continues")
    session(THREAD, "reviewed it with the platform team")

    banner("ACT 1 — CONTROL, new process, same file, different thread")
    session(OTHER_THREAD, "unrelated work")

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
        "\n  One file, two threads, no interference. Restoring a session is"
        " reading\n  the last checkpoint for a thread id — there is no session"
        " object anywhere."
    )

    banner("ACT 2 — serialized handoff, session 1 writes to sqlite")
    session(HANDOFF_THREAD, "drafted the migration plan")

    banner("ACT 2 — export the checkpoint out of the database")
    spawn("export_checkpoint.py", HANDOFF_THREAD)

    banner("ACT 2 — load it into an empty InMemorySaver and continue")
    spawn("import_session.py", "reviewed it with the platform team")


if __name__ == "__main__":
    main()
