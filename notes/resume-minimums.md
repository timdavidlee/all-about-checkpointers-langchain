# Minimum durable record to resume a thread

Verified against langgraph 1.2.11, langgraph-checkpoint 4.2.0,
langgraph-checkpoint-sqlite 3.1.1, Python 3.14.

Question: to continue a conversation, how much has to be saved, and how many
steps?

Short answer: one checkpoint. The latest. History is for time travel and
forking, not for resume.

## One tuple, not a series

[`snippets/resume_from_one_checkpoint.py`](../snippets/resume_from_one_checkpoint.py)
runs three turns, throws away eleven of the twelve checkpoints, `put`s the
survivor into an empty `InMemorySaver`, and runs a fourth turn:

```
  source thread     12 checkpoints, 3 turns
  keeping           1 (the latest), discarding 11
  checkpoint keys   channel_values, channel_versions, id, ts, updated_channels, v, versions_seen
  channel_values    question, sql, turns
  metadata          {'source': 'loop', 'step': 10, 'parents': {}}
  pending_writes    none — turn ended clean
```

The baseline row below is that restore. Four turns, from one tuple, on a
different backend than wrote it.
[`scenarios/resume-after-restart`](../scenarios/resume-after-restart/) proves the
cross-process half of the same claim.

Four checkpoints per turn in this graph — one per superstep plus the input
checkpoint. Twelve for three turns. Eleven of them are optional for continuing.

## Field by field

Same restore, one field removed each time:

```
  restore into an empty InMemorySaver, then run turn 4:
  full tuple (baseline)               OK    4 turns after resume
  no checkpoint['versions_seen']      FAIL  KeyError: 'versions_seen'
  no checkpoint['channel_versions']   FAIL  KeyError: 'channel_versions'
  no checkpoint['updated_channels']   OK    4 turns after resume
  no checkpoint['ts']                 OK    4 turns after resume
  no checkpoint['v']                  FAIL  KeyError: 'v'
  no metadata['step']                 FAIL  KeyError: 'step'
  no metadata['source']               OK    4 turns after resume
  no metadata['parents']              OK    4 turns after resume
  no channel_values['turns']          OK    1 turn after resume   ** silent loss **
  no channel_values['sql']            OK    4 turns after resume
  no channel_values['question']       OK    4 turns after resume
```

Three outcomes, not two.

**Required.** `v`, `channel_versions`, `versions_seen`, `metadata["step"]`.
Removing any raises a `KeyError` at `put` or at loop entry. `channel_versions`
and `versions_seen` are the pair that decides which nodes have already seen
which channel values — that is, what runs next. Lose them and there is no
resume, only a restart.

**Optional.** `ts`, `updated_channels`, `metadata["source"]`,
`metadata["parents"]`. Bookkeeping and provenance. History display and fork
lineage want them. The next superstep does not.

**Dangerous.** Channel values. Dropping `turns` resumed cleanly and reported one
turn instead of four. No error, no warning — the accumulated conversation was
simply gone. The channels that carry state that matters are exactly the ones
whose absence is silent. Dropping `sql` and `question` cost nothing here only
because both get rewritten every turn.

So: transport and storage layers must not be selective about `channel_values`.
The loud failures police themselves. The quiet one does not.

## Interrupts need more than the checkpoint

A checkpoint is not the whole durable record. Tasks that finished in a superstep
that then paused have their results in `checkpoint_writes`, not in the
checkpoint.

[`snippets/pending_writes_on_resume.py`](../snippets/pending_writes_on_resume.py)
fans out to two nodes in one superstep — `charge`, which does non-idempotent
work, and `review`, which calls `interrupt()`:

```
  paused at         ('review',)
  side effects      ['sales by region']
  channel_values    branch:to:charge, branch:to:review, charged, question, sql, turns
  pending_writes    __interrupt__, branch:to:execute, charged

  restore the pause into an empty saver, then resume:
  with pending writes       charged=['sales by region']  charge re-ran: no
  without pending writes    charged=['sales by region']  charge re-ran: ['sales by region']
```

`charged` is identical either way. The side-effect log is not. Drop the pending
writes and `charge` runs a second time — and the resulting state cannot tell you
it happened. A double charge that reconciles perfectly.

Two practical notes. `pending_writes` is `[(task_id, channel, value), ...]` and
a paused superstep spans several tasks; replaying them all under one task id
re-runs the others. Their order varies run to run, since tasks finish when they
finish.

So the minimum is one checkpoint **plus its pending writes** whenever a thread
can pause mid-superstep. For a thread that only ever rests between turns,
`pending_writes` comes back empty and the checkpoint alone is the record.

## How many steps get written

Same graph, one interrupted-then-resumed turn:

```
  checkpoints written for one interrupted-then-resumed turn:
    durability=sync     5 checkpoints
    durability=async    5 checkpoints
    durability=exit     2 checkpoints
```

`"sync"` and `"async"` differ in when the write is awaited, not in how many.
`"exit"` writes once per `invoke`.

The tradeoff is granularity, not correctness. Under `"exit"` a crash mid-run
rewinds to the start of the run — every node re-executes, side effects included.
Under `"sync"` it rewinds to the last superstep. Choose per invocation: `"exit"`
for a cheap idempotent run where write volume matters, `"sync"` where a node
does something you cannot afford to repeat.

## Summary

| Need | Minimum |
|---|---|
| Continue a conversation | Latest checkpoint. `v`, `channel_versions`, `versions_seen`, `metadata["step"]`, and all of `channel_values`. |
| Resume from an interrupt | The above plus `pending_writes`, grouped by task id. |
| Survive a mid-run crash at superstep granularity | `durability="sync"`, one checkpoint per superstep. |
| Time travel, fork, replay | The full series. This is the only thing history is for. |
