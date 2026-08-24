# scenarios

End-to-end situations. Multiple moving parts, a real failure or workflow, run
start to finish.

Distinct from `snippets/`. A snippet isolates one mechanism. A scenario puts
several under load and shows what the checkpointer does when things go wrong.

## Index

- [`sql-question-report/`](sql-question-report/) — human questions against SQL,
  approval gate on every query, formatted report. Built twice: explicit
  `StateGraph` and LangChain v1 `create_agent`. Same behavior, different
  checkpoint payloads. A fourth question calls a JSON tool instead of the
  database — the DAG keeps a dict, the agent keeps the `json.dumps` of it.
  Carries a 50k-row growth probe (table size does not move the checkpointer,
  result size does) and a third build that holds a follow-up conversation in
  typed slots instead of a transcript.

- [`resume-after-restart/`](resume-after-restart/) — a question, rows back,
  process exits. A new process asks a follow-up about those rows and resolves it
  against restored state; a control thread gets the same question and cannot.
  Two restore paths: shared sqlite file, or the checkpoint serialized to msgpack
  and loaded into an empty `InMemorySaver`.

Candidates:

- Crash mid-run. Kill the process between supersteps, resume from last
  checkpoint. Distinct from `resume-after-restart/`, which exits cleanly — the
  open question is pending writes and partial task results.
- Interrupt and approve. Pause on a tool call, inspect state, resume with edits.
- Fork a thread. Rewind to an earlier checkpoint, branch, compare both series.
- Swap savers. Same graph, memory vs SQLite vs Postgres, same thread semantics.
- Concurrent writers. Two runs, one thread ID. What wins, what races.
- Migration. Checkpoints written under one schema, read under the next.

## Layout

One directory per scenario. Inside:

- `README.md` — setup, what to watch, what the run proves.
- Runnable entry point. No args.
- Captured output from a real run.

Scenarios may span files where a snippet may not. Still no shared helpers across
scenarios — each directory stands alone.
