# DeltaChannel

Beta in langgraph 1.2.11 / langgraph-checkpoint 4.2.0. Verified against those,
Python 3.14.

The one lever that attacks the quadratic term in
[`checkpoint-growth.md`](checkpoint-growth.md) without changing what state holds.

## Mechanism

Normal channel: the checkpoint stores the full value. Every superstep rewrites
it. Accumulating channel, N turns, and turn N pays for turns 1..N again.

`DeltaChannel`: the checkpoint stores a sentinel. Values live as writes in
`checkpoint_writes`. Reading walks the ancestor chain, accumulating writes until
it reaches an ancestor whose `channel_values` holds a `_DeltaSnapshot` blob.

Snapshot cadence, from the class docstring, fires on either counter:

- per-channel update count reaches `snapshot_frequency` (default 1000)
- supersteps since last snapshot reach `DELTA_MAX_SUPERSTEPS_SINCE_SNAPSHOT`
  (default 5000, env-overridable)

The second bound exists so a channel that stops receiving writes cannot force an
unbounded ancestor walk.

## Reducer contract

`(state, list_of_writes) -> new_state`. Batch, not single write. And it must be
batching-invariant:

```
reducer(reducer(state, xs), ys) == reducer(state, xs + ys)
```

Replay folds ancestor writes in larger batches than they were produced in. A
reducer that notices the difference reconstructs the wrong state. No check
enforces this.

## Measured

[`snippets/delta_channel_growth.py`](../snippets/delta_channel_growth.py). Same
graph, same rows held, only the channel type differs:

```
  200 rows per node, 2 nodes per turn, one thread

  channel        turns   rows held  ckpts    ckpt db
  operator.add       2         800      8   432.0 KB
  DeltaChannel       2         800      8   124.0 KB   3x smaller

  operator.add       4       1,600     16  1556.0 KB
  DeltaChannel       4       1,600     16   228.0 KB   7x smaller

  operator.add       8       3,200     32  5928.0 KB
  DeltaChannel       8       3,200     32   444.0 KB   13x smaller

  operator.add      16       6,400     64 23152.0 KB
  DeltaChannel      16       6,400     64   864.0 KB   27x smaller
```

Read the `rows held` column first. Identical on every line — both variants hold
the same state. Checkpoint count identical too. Only the bytes differ, and the
ratio grows with turns because one curve is quadratic and the other is not.

## Ownership

First-party LangChain. Not community. MIT, `github.com/langchain-ai/langgraph`.

Spans three libs, one release train:

| Piece | Lib | Path |
|---|---|---|
| The channel | `langgraph` | `langgraph/channels/delta.py`, exported from `langgraph.channels` |
| Persistence contract | `langgraph-checkpoint` | `get_delta_channel_history` on `BaseCheckpointSaver`, `_DeltaSnapshot` in `serde/types.py`, `counters_since_delta_snapshot` in `CheckpointMetadata` |
| Per-backend read | each saver | `checkpoint/sqlite/_delta.py` here, `BasePostgresSaver` upstream |

## What beta means here

The docstring says the API and on-disk representation may change. Threads
written today are expected to stay readable. Not stable: the `_DeltaSnapshot`
blob shape, the `get_delta_channel_history` signature, the
`counters_since_delta_snapshot` metadata field — which carries its own beta
warning in `CheckpointMetadata`.

## Three hazards

**Pruning severs the chain.** The `BaseCheckpointSaver.prune` docstring is
explicit. A naive `keep_latest` drops intermediate checkpoints and their writes;
the surviving "latest" is rarely a snapshot point, so its delta channels
reconstruct as **empty**. No error — `get_delta_channel_history` simply returns
no seed. The three documented safe options: preserve every ancestor back to the
nearest full snapshot, force a fresh snapshot onto the kept checkpoint before
deleting ancestors, or skip pruning delta-using threads entirely.

**Third-party savers need their own implementation.** Redis, Mongo, DynamoDB,
and the rest each have to implement `get_delta_channel_history`. Missing or
wrong, delta channels reconstruct empty — same silent failure. Verify before
adopting on any non-first-party backend.

**The messages reducer is further back than the channel.**
`_messages_delta_reducer` in `langgraph/graph/message.py` is underscore-private
and labeled experimental. Its own docstring disclaims parity with
`add_messages`: `REMOVE_ALL_MESSAGES`, unknown-id `RemoveMessage` errors,
missing-id UUID assignment, and `BaseMessageChunk` conversion are unhandled. The
delta path for a message list exists. It is not the supported default.

## When it fits

Append-only channel, many supersteps, batching-invariant reducer, no pruning job
that walks ancestors — or a pruning job that already knows about snapshots.

When it does not: channels that get rewritten rather than appended to (the
sentinel buys nothing), reducers that dedupe or reorder against full state,
threads short enough that the quadratic term never matters.
