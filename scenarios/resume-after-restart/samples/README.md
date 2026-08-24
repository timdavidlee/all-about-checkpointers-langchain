# samples

One exported checkpoint, in both forms. Act 2 of this scenario hands exactly this
between processes.

- `checkpoint.msgpack` — 1,477 B. The artifact. What `import_session.py` reads
  and `put`s into an empty `InMemorySaver`.
- `checkpoint.json` — the same envelope with its payloads decoded. For reading.
  Not loadable: the decode is one-way, and `import_session.py` does not accept it.

Both hold thread `handoff-shipments` at step 1 — the question asked, the answer
given, the rows behind it, `turns=1`.

## What to look at

`channel_values` is the state, and the whole first turn is in it:

- `messages` — two entries, `type: human` and `type: ai`. The question as typed
  and the sentence that answered it, each with the id `add_messages` assigned.
  This is what a serialized LangChain transcript looks like on disk.
- `rows` — four `[region, count]` pairs. The result set, structured, not
  re-parsed out of the AIMessage that described it. This is what the second turn
  takes `min` over, one process later.
- `turns` — 1.

Next to them, `channel_versions` and `versions_seen` — the bookkeeping that
decides what runs next on resume, carried in the same blob.

`parent_checkpoint_id` points at step 0. It travels with the envelope but the
parent does not, which is why the importing process has a thread one checkpoint
deep. `get_state_history` there returns exactly one entry.

`metadata` is three fields: `source: loop`, `step: 1`, `parents: {}`.

The JSON view spells messages out as field dicts rather than `repr` strings —
`export_checkpoint.jsonable` handles `BaseMessage` specially, because the
transcript is the thing this sample exists to show.

## Regenerate

```bash
uv run python scenarios/resume-after-restart/run.py
```

```bash
uv run python scenarios/resume-after-restart/export_checkpoint.py handoff-shipments samples
```

Second argument is the destination. Without it the export lands in `_run/`,
which is where `run.py` puts the working copy — the committed sample is a
deliberate second call, not a side effect of every run.

## Tracking

Root `.gitattributes` marks everything under any `samples/` directory `-diff
-merge linguist-generated=true`. The msgpack is binary regardless; the attribute
keeps the JSON view from spilling into diffs too.

Checkpoint ids, message ids, and timestamps are per-run. Re-exporting always
writes new bytes, so do it when behavior changes, not by habit.
