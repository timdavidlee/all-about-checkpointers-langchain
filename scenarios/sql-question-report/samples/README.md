# samples

Checkpoint payloads from a real run of this scenario. Reference material — read
them, do not diff them.

- `dag-thread-checkpoints.json` — 24 checkpoints, ~126 KB. Typed state:
  `question`, `sql`, `columns`, `rows`, `clock`, accumulated `turns`.
- `agent-thread-checkpoints.json` — 28 checkpoints, ~194 KB. A message
  transcript. Same four questions, same answers, 54% more bytes.

Same thread ID (`analyst-session-1`), same saver. The size gap is the scenario's
whole argument, in stored bytes.

Two greps make the divergence concrete:

- `"rows"` — a channel in the DAG dump, absent from the agent dump. The agent's
  row data is pipe-delimited text inside `ToolMessage.content`.
- `dst_from` — a map key in the DAG dump (`clock` channel, `turns[3].payload`),
  a substring of a JSON string literal in the agent dump.

## Regenerate

Run a driver first — the dumper reads the SQLite files left in `_run/`.

```bash
uv run python scenarios/sql-question-report/dag/run.py
```

```bash
uv run python scenarios/sql-question-report/dump_checkpoints.py
```

Missing DB is skipped, not an error. Dump either variant alone.

## Shape

One object per file:

- `checkpoints` — oldest first. `SqliteSaver.list` yields newest first; the
  dumper reverses it so the file reads as a timeline.
- Each entry: `config`, `parent_config`, `metadata`, `checkpoint`,
  `pending_writes`. Pending writes are named triples here — upstream they are
  bare `(task_id, channel, value)` tuples.
- `checkpoint.updated_channels` is what the superstep committed.
  `checkpoint.channel_values` is everything live at that point. Read them
  together; the difference is what carried forward untouched.

Absolute paths under the repo root are rewritten to `<repo>`. The DAG variant
checkpoints `db_path` as a channel, so the raw payload holds a machine-specific
path.

## Tracking

Root `.gitattributes` marks everything under any `samples/` directory `-diff
-merge linguist-generated=true`. Git reports "Binary files differ"; GitHub
collapses the hunk. Full content still lands in history — the attribute changes
presentation, not storage.

## Churn

Sorted keys and fixed indent make a re-dump of the same DB byte-identical, so
regenerating without rerunning stores no new blob.

A fresh driver run does not. Checkpoint ids are UUIDv6, timestamps are wall
clock, and channel versions carry a random suffix — all of them change, all of
them are the thing being demonstrated, none of them get normalized away. Re-dump
when behavior changes, not as a habit.
