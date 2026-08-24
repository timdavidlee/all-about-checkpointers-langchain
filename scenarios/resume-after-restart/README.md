# resume-after-restart

One turn. Process exits. New process picks the thread up and continues.

The smallest thing a checkpointer does, isolated. No interrupts, no approval
gate, no tools — a single node that appends to a log and increments a counter.
Everything interesting happens between the two processes.

## Run

No arguments, no API key, no network. From this directory:

```bash
uv run python run.py
```

`run.py` spawns every session as a real subprocess. The separation is the point:
in one process a checkpointer is indistinguishable from a local variable.

Two acts. Act 1 restores by sharing storage — session 2 reopens the same sqlite
file. Act 2 restores by moving the serialized checkpoint into a different saver
entirely.

## What happens

```
SESSION 1 — cold start, one turn, then exit
  pid      42270
  restored nothing — cold thread, no checkpoint to read
  invoking "drafted the migration plan"
  now      1 turn(s), 3 checkpoints, last id ...502628e3

SESSION 2 — new process, same thread, continues
  pid      42271
  restored 1 turn(s), 3 checkpoints, last id ...502628e3
           1. drafted the migration plan
  invoking "reviewed it with the platform team"
  now      2 turn(s), 6 checkpoints, last id ...dbf25404
```

Different pid. Same checkpoint id — session 2 opens on exactly the one session 1
signed off with. The two processes share a sqlite path and a thread id, nothing
else.

## What restores, and when

Before the graph runs at all:

```python
before = graph.get_state(config)
```

That is the restore. A straight read of the last checkpoint for that thread. No
session object is reconstructed, because none ever existed — `get_state` returns
the channel values as they were written.

`record` then increments a counter it never received as input:

```python
return {"log": [state["message"]], "turns": state.get("turns", 0) + 1}
```

Same code both sessions. Session 1 sees no `turns` and defaults to 0; session 2
sees 1. The difference came off disk.

The graph itself is rebuilt from scratch in each process. Graph is code, state is
data — only the second is persisted, and nothing in the file describes the nodes.
Point `session.py` at a different graph shape and the old checkpoints still load;
whether they still make sense is on you.

## Three checkpoints per turn

```
step -1  input  next=('__start__',)  turns=None
step  0  loop   next=('record',)     turns=None
step  1  loop   next=()              turns=1
step  2  input  next=('__start__',)  turns=1      <- session 2 starts here
step  3  loop   next=('record',)     turns=1
step  4  loop   next=()              turns=2
```

One `invoke` writes three: the input, the superstep before the node runs, the
superstep after. Session 2 does not append to step 1 — it reads it, then writes
steps 2 through 4 with step 1 as parent. The series is a chain, not a log.

## The control

A third process, same file, different thread id, restores nothing:

```
  migration-notes          6 checkpoints
  someone-elses-notes      3 checkpoints
                            28.0 KB on disk
```

Both threads live in one file with no interference. Restoring a session is
reading the last checkpoint for a thread id. That is the entire mechanism —
"session" is not a thing the library models.

## The other restore path

Act 1 shares storage. Both processes open the same sqlite file, so session 2
does not *load* anything — it queries a database that already holds the thread.

Act 2 moves the checkpoint itself. `export_checkpoint.py` pulls the latest tuple
and re-serializes it with the saver's own serde:

```
  source   _run/session.db (thread handoff-notes)
  exported _run/checkpoint.msgpack
  id       ...7e844f87
  channels log, message, turns
  size     954 B msgpack
           1,190 B if wrapped in JSON with base64 (+25%)
```

The envelope, as a dict before packing:

```python
{
    "thread_id": "handoff-notes",
    "checkpoint_id": "1f19f5e4-...-7e844f87",
    "parent_checkpoint_id": "1f19f5e4-...-1b9c40a2",
    "checkpoint": {"type": "msgpack", "payload": b"\x87\xa1v\x04\xa2ts..."},
    "metadata": {"type": "msgpack", "payload": b"\x83\xa6source\xa4loop..."},
}
```

`dumps_typed` returns `(type_tag, bytes)` and the tag is not decoration —
`loads_typed` needs it to decode. For a checkpoint the tag comes back `msgpack`:
the serde already packs with `ormsgpack`, a hard dependency of
langgraph-checkpoint.

So the envelope is msgpack as well, written with the same library. JSON was the
obvious first choice and the wrong one — the payload is binary, so it would need
base64, inflating the payload by a third and the file by a quarter to hold bytes
that were already a fine wire format. `channel_values` rides inside the
checkpoint, so one blob carries the whole state.

A committed copy of both forms is in [`samples/`](samples/) — the msgpack and a
decoded JSON view of the same checkpoint, if you would rather read one than run
the scenario to produce it.

`import_session.py` never opens the database:

```
  saver    InMemorySaver, constructed empty — no sqlite file opened
  cold     get_state -> nothing
  loaded   _run/checkpoint.msgpack
           id ...7e844f87
  warm     get_state -> 1 turn(s)
           1. drafted the migration plan
  invoking "reviewed it with the platform team"
  now      2 turn(s)
```

Empty saver, cold read returns nothing, one `put` and the same graph resumes the
thread. Two loads:

```python
written = saver.put(parent, checkpoint, metadata, checkpoint["channel_versions"])
```

`put` takes the **parent** config and returns the config naming what it wrote.
`new_versions` decides which channel values get stored — passing the full version
map rehydrates every channel rather than a delta.

Written by `SqliteSaver`, restored into `InMemorySaver`, resumed by the same
graph. A checkpoint is a value. It is not bound to the backend that produced it,
and moving it needs no export format of your own.

Two caveats the run states outright. The importing saver is memory-only, so turn
2 dies with the process unless it is exported again. And a single checkpoint is
not a thread — `get_state_history` in that process returns exactly one entry
(step 1, `turns=1`), because that is all that was handed over. Carrying history
means exporting `list()`, not `get_tuple()`.

## What this does not show

Clean exit. Session 1 finished its superstep and closed the connection before
session 2 started. A process killed *mid*-superstep is a different question —
pending writes, partial task results, what the resume replays rather than
restores. Separate scenario; see the candidate list in
[../README.md](../README.md).

## Files

- `session.py` — one process, one session. Graph definition, restore, one turn.
  Takes a thread id and a message.
- `export_checkpoint.py` — latest checkpoint for a thread, re-serialized to a
  portable envelope, plus a decoded JSON view. Takes an optional destination
  directory; defaults to `_run/`.
- `import_session.py` — empty `InMemorySaver`, loads the envelope, continues.
  Never opens the sqlite file.
- `run.py` — spawns every session in both acts, then reports what the file holds.
- `output.txt` — captured run.
- `samples/` — one exported checkpoint, msgpack and decoded. Tracked, not
  diffed. See [samples/README.md](samples/README.md).
