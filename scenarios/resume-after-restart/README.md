# resume-after-restart

A question, rows back, process exits. New process asks a follow-up about those
rows and answers it.

The smallest thing a checkpointer does, isolated. No interrupts, no approval
gate, no tools — one node that answers and counts. Everything interesting
happens between the two processes.

The follow-up is the load-bearing part. `which of those was lowest?` names
nothing on its own. Its subject is four rows produced by an earlier process that
no longer exists. Resolve it and the state came back; the answer is not reachable
any other way.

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
SESSION 1 — cold start, one question, rows back, then exit
  pid      75917
  thread   q3-shipments
  restored nothing — cold thread, no checkpoint to read
  asking   "how many orders shipped by region last quarter?"
  answered "1,253 orders across 4 regions: west 412, northeast 356, south 298, midwest 187."
  rows     west 412, northeast 356, south 298, midwest 187   (4 rows in state)
  now      1 turn(s), 2 messages, 3 checkpoints, last id ...509bc9e9

SESSION 2 — new process, same thread, follow-up
  pid      75918
  restored 1 turn(s), 3 checkpoints, last id ...509bc9e9
           human  how many orders shipped by region last quarter?
           ai     1,253 orders across 4 regions: west 412, northeast 356, south 298, midwest 187.
           rows   west 412, northeast 356, south 298, midwest 187
  asking   "which of those was lowest?"
  answered "midwest, 187 orders — 15% of the 1,253."
  rows     west 412, northeast 356, south 298, midwest 187   (4 rows in state)
  now      2 turn(s), 4 messages, 6 checkpoints, last id ...d6104307
```

Different pid. Same checkpoint id — session 2 opens on exactly the one session 1
signed off with. The two processes share a sqlite path and a thread id, nothing
else. `midwest` and `187` were never in session 2's inputs.

Watch the two `rows` lines. Session 1 prints the result set it built. Session 2
prints the same four rows before it has computed anything — an overwrite channel
the follow-up never wrote, so what shows there is what came off disk.

## Two channels, two jobs

```python
class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    rows: list[list]
    turns: int
```

`messages` is the transcript — a reducer channel, so session 2 appends to what
session 1 left. `rows` is the result set held apart from the prose that
described it, on a plain overwrite channel: a new lookup replaces it, a follow-up
leaves it alone.

Splitting them is deliberate. The transcript carries the numbers too, inside an
AIMessage, as English. A follow-up that has to re-parse its own earlier sentence
is answering from a rendering, not from data. Keeping the rows structured is what
lets the second turn compute `min` instead of read prose.

## What restores, and when

Before the graph runs at all:

```python
before = graph.get_state(config)
```

That is the restore. A straight read of the last checkpoint for that thread. No
session object is reconstructed, because none ever existed — `get_state` returns
the channel values as they were written.

`answer` then reads rows it never received as input:

```python
text, rows = respond(question, state.get("rows", []))
```

Same code both sessions. Session 1 sees no `rows` and runs the lookup; session 2
sees four and resolves the pronoun against them. The difference came off disk.

The graph itself is rebuilt from scratch in each process. Graph is code, state is
data — only the second is persisted, and nothing in the file describes the nodes.
Point `session.py` at a different graph shape and the old checkpoints still load;
whether they still make sense is on you.

## Three checkpoints per turn

```
step -1  input  next=('__start__',)  msgs=0  rows=0  turns=None
step  0  loop   next=('answer',)     msgs=1  rows=0  turns=None
step  1  loop   next=()              msgs=2  rows=4  turns=1
step  2  input  next=('__start__',)  msgs=2  rows=4  turns=1   <- session 2 starts here
step  3  loop   next=('answer',)     msgs=3  rows=4  turns=1
step  4  loop   next=()              msgs=4  rows=4  turns=2
```

One `invoke` writes three: the input, the superstep before the node runs, the
superstep after. Session 2 does not append to step 1 — it reads it, then writes
steps 2 through 4 with step 1 as parent. The series is a chain, not a log.

Step 2 is worth a look. The follow-up question is already in `messages` and the
rows are already beside it, before the node has run at all. The reducer merged
the new input into restored state; that merge is the restore doing its work.

## The control

A third process, same file, same follow-up, different thread id:

```
  asking   "which of those was lowest?"
  answered "No earlier result on this thread. Nothing for the pronoun to name."
```

```
  q3-shipments             6 checkpoints
  someone-elses-thread     3 checkpoints
                            36.0 KB on disk
```

Same question, same code, same database file. One thread answers it, one cannot.
Both live in one file with no interference. Restoring a session is reading the
last checkpoint for a thread id. That is the entire mechanism — "session" is not
a thing the library models.

## The other restore path

Act 1 shares storage. Both processes open the same sqlite file, so session 2
does not *load* anything — it queries a database that already holds the thread.

Act 2 moves the checkpoint itself. `export_checkpoint.py` pulls the latest tuple
and re-serializes it with the saver's own serde:

```
  source   _run/session.db (thread handoff-shipments)
  exported _run/checkpoint.msgpack
  id       ...3b3fe650
  channels messages, rows, turns
  size     1,477 B msgpack
           1,886 B if wrapped in JSON with base64 (+28%)
```

The envelope, as a dict before packing:

```python
{
    "thread_id": "handoff-shipments",
    "checkpoint_id": "1f19f64f-738c-6c34-8001-04953b3fe650",
    "parent_checkpoint_id": "1f19f64f-738c-60fe-8000-7c35177e4edd",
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
checkpoint, so one blob carries the whole state: transcript, rows, counter.

A committed copy of both forms is in [`samples/`](samples/) — the msgpack and a
decoded JSON view of the same checkpoint, if you would rather read one than run
the scenario to produce it.

`import_session.py` never opens the database:

```
  saver    InMemorySaver, constructed empty — no sqlite file opened
  cold     get_state -> nothing
  loaded   _run/checkpoint.msgpack
           id ...3b3fe650
  warm     get_state -> 1 turn(s)
           human  how many orders shipped by region last quarter?
           ai     1,253 orders across 4 regions: west 412, northeast 356, south 298, midwest 187.
           rows   west 412, northeast 356, south 298, midwest 187
  asking   "which of those was lowest?"
  answered "midwest, 187 orders — 15% of the 1,253."
  rows     west 412, northeast 356, south 298, midwest 187   (4 rows in state)
```

Empty saver, cold read returns nothing, one `put` and the same graph answers the
follow-up. The rows it took `min` over arrived as bytes.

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

## The model is a stand-in

`respond` is a dozen lines of Python, not an API call. Two branches: a question
with no pronoun runs the lookup, a question with one answers from `rows`. The
script handles the one follow-up this scenario asks — "lowest".

Enough for what is being shown. Swap a real model in and the sentence gets parsed
properly, but nothing about the restore changes: the model would still be handed
a transcript and a result set that a dead process produced, and the checkpointer
is what put them in its hands. Scripted keeps the run offline, deterministic, and
re-runnable to the same numbers.

## What this does not show

Clean exit. Session 1 finished its superstep and closed the connection before
session 2 started. A process killed *mid*-superstep is a different question —
pending writes, partial task results, what the resume replays rather than
restores. Separate scenario; see the candidate list in
[../README.md](../README.md).

Growth. Four messages and four rows is not a context problem. What a transcript
costs as it runs long, and what typed slots cost instead, is
[`sql-question-report/`](../sql-question-report/).

## Files

- `session.py` — one process, one session. Graph definition, the scripted
  responder, restore, one turn. Takes a thread id and a question.
- `export_checkpoint.py` — latest checkpoint for a thread, re-serialized to a
  portable envelope, plus a decoded JSON view. Takes an optional destination
  directory; defaults to `_run/`.
- `import_session.py` — empty `InMemorySaver`, loads the envelope, answers the
  follow-up. Never opens the sqlite file.
- `run.py` — spawns every session in both acts, then reports what the file holds.
- `output.txt` — captured run.
- `samples/` — one exported checkpoint, msgpack and decoded. Tracked, not
  diffed. See [samples/README.md](samples/README.md).
