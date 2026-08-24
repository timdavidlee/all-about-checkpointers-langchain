# samples

One exported checkpoint, in both forms. Act 2 of this scenario hands exactly this
between processes.

- `checkpoint.msgpack` — 957 B. The artifact. What `import_session.py` reads and
  `put`s into an empty `InMemorySaver`.
- `checkpoint.json` — the same envelope with its payloads decoded. For reading.
  Not loadable: the decode is one-way, and `import_session.py` does not accept it.

Both hold thread `handoff-notes` at step 1 — one turn recorded, `turns=1`,
`log` holding a single entry.

## What to look at

`channel_values` is the state. Three channels, and the whole conversation is
`log` plus a counter. Next to it, `channel_versions` and `versions_seen` — the
bookkeeping that decides what runs next on resume, carried in the same blob.

`parent_checkpoint_id` points at step 0. It travels with the envelope but the
parent does not, which is why the importing process has a thread one checkpoint
deep. `get_state_history` there returns exactly one entry.

`metadata` is three fields: `source: loop`, `step: 1`, `parents: {}`.

## Regenerate

```bash
uv run python scenarios/resume-after-restart/run.py
```

```bash
uv run python scenarios/resume-after-restart/export_checkpoint.py handoff-notes samples
```

Second argument is the destination. Without it the export lands in `_run/`,
which is where `run.py` puts the working copy — the committed sample is a
deliberate second call, not a side effect of every run.

## Tracking

Root `.gitattributes` marks everything under any `samples/` directory `-diff
-merge linguist-generated=true`. The msgpack is binary regardless; the attribute
keeps the JSON view from spilling into diffs too.

Checkpoint ids and timestamps are per-run. Re-exporting always writes new bytes,
so do it when behavior changes, not by habit.
