# What a checkpoint costs

Verified against langgraph 1.2.11, langgraph-checkpoint 4.2.0,
langgraph-checkpoint-sqlite 3.1.1, Python 3.14.

## The rule

A checkpoint is a full state snapshot. Not a delta. Every superstep writes every
live channel.

Two consequences, and every sizing surprise comes from one of them.

**Cost tracks what a node returns, not what it touches.** Rows a query scans are
invisible. Rows it returns into state are durable.

**An accumulating channel is quadratic.** Turn N holds turns 1..N. Each of the
supersteps in turn N rewrites that whole accumulation. N turns, S supersteps
each, and the bytes go as S·N².

Neither is a defect. Full snapshots are what make resume, fork, and time travel
work. Cost is proportional to what you decided state should hold.

## Measured

From [`scenarios/sql-question-report`](../scenarios/sql-question-report/), which
runs an analyst workflow against a 50k-row sales table.

Table size does not move the checkpointer:

```
A. table size grows, query stays an aggregate
   table rows    data db   result  ckpts  serialized    ckpt db
        1,000    52.0 KB        4      6      8.8 KB    32.0 KB
       10,000   444.0 KB        4      6      8.8 KB    32.0 KB
       50,000     2.2 MB        4      6      8.8 KB    32.0 KB
```

50x the table. Zero bytes of checkpoint movement.

Result size decides everything:

```
B. one 50k table, the question decides the result size
   question                        rows  ckpts  serialized    ckpt db  bytes/row
   which order was largest?           1      6      8.5 KB    32.0 KB      8,726
   top 100 orders by amount         100      6     27.4 KB    56.0 KB        281
   show me the top 10,000        10,000      6      1.9 MB     1.9 MB        198
   give me every order           50,000      6      9.4 MB     9.5 MB        198
```

"Top 100" and "top 10,000" are a phrasing difference to the analyst. Three
orders of magnitude to the checkpointer.

The quadratic term, three turns of the same question:

```
C. "show me the top 10,000" three times, one thread
   turn  rows held  ckpts  serialized    ckpt db  vs turn 1
      1     10,000      6      1.9 MB     2.1 MB       1.0x
      2     20,000     12      7.6 MB     8.6 MB       4.0x
      3     30,000     18     15.5 MB    18.7 MB       8.2x
```

3x the rows, 8.2x the bytes. One analyst, three questions, 18.7 MB. Nothing
crashed. Nothing warned.

## Levers, in order of leverage

**1. Checkpoint the handle, not the payload.** SQL text, row count, a digest,
the first few rows. Re-run the query when the report needs the bulk. Highest
leverage by a wide margin, and usually a one-line change in whichever node
returns the result.

**2. Own the state schema.** A transcript-as-state agent cannot do #1. A tool
result *is* state the moment the tool returns; 10,000 rows of `ToolMessage`
content are durable before any trimming middleware runs. Measured on identical
answers: 127 KB agent versus 99 KB typed DAG at three turns, 1.8 MB versus
635 KB at 24.

**3. Bound what accumulates.** A fixed-width slot table beats an append-only
list for holding referents. Cap any digest channel at the last few turns. In the
scenario's `conversation/` variant, `focus` is O(1) by construction and `digest`
needed an explicit cap to go flat.

**4. `DeltaChannel` for genuinely append-only channels.** Turns the S·N² rewrite
into linear. 27x smaller at 16 turns, same state held — see
[`delta-channel.md`](delta-channel.md). Beta, with a real pruning hazard. Read
that note before adopting.

**5. `durability`.** `"sync"` and `"async"` write per superstep. `"exit"` writes
once per `invoke` — 5 checkpoints down to 2 on one interrupted turn, measured in
[`resume-minimums.md`](resume-minimums.md). Buys write volume, costs mid-run
resume granularity. Per-invocation, not global.

**6. Backend choice.** Postgres keys channel blobs by `(thread, ns, channel,
version)` in a separate table, so an unchanged channel is not rewritten each
superstep. SQLite inlines `channel_values` into the checkpoint row — which is
why the numbers above are as steep as they are. `sqlite/_delta.py` upstream
spells out the difference.

**7. Retention.** No default TTL outside Redis. Threads live until deleted.
`delete_thread` is the one lifecycle method the shipped memory and sqlite savers
actually implement at these versions — `prune`, `delete_for_runs`, and
`copy_thread` are declared on `BaseCheckpointSaver` and raise
`NotImplementedError` there. Check your saver before designing a retention job
around them. Decide the policy before the first production thread.
