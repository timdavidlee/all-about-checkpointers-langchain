# notes

Prose on mechanism. What the checkpointer does, why it does it, what it costs.

Distinct from the other two. A snippet isolates one mechanism and runs. A
scenario puts several under load. A note explains why, and carries the captured
output that proves it.

Every number here came out of a run in this repo. Where a note quotes output, it
names the file that produced it. No hypothetical transcripts.

## Index

- [`checkpoint-anatomy.md`](checkpoint-anatomy.md) — every field of a checkpoint
  tuple, key by key. Config, envelope, payload, metadata, pending writes. What
  each one does and which ones resume actually reads.
- [`checkpoint-growth.md`](checkpoint-growth.md) — what a checkpoint costs, what
  drives the cost, which levers actually move it. Full-snapshot semantics, the
  quadratic term, and where each mitigation applies.
- [`checkpoints-vs-agentcore-memory.md`](checkpoints-vs-agentcore-memory.md) —
  checkpoint versus AWS AgentCore Memory. Execution state versus derived
  knowledge, the four strategies mapped to their LangGraph counterparts, and
  what `langgraph-checkpoint-aws` 1.2.2 actually does.
- [`context-trimming-and-checkpoints.md`](context-trimming-and-checkpoints.md) —
  where trimming happens decides whether the checkpointer stores less. Prompt-time
  edits are invisible to it; a state write shrinks the channel forward only.
  Measured, plus the `REMOVE_ALL_MESSAGES` gotcha on `DeltaChannel`.
- [`deepagents-summarization.md`](deepagents-summarization.md) — deepagents 0.7.8
  compaction. Four eviction layers, why the compacted prompt is derived rather
  than written back to `messages`, and what that costs the checkpoint.
- [`delta-channel.md`](delta-channel.md) — `DeltaChannel`, beta in langgraph
  1.2.11. Ownership across three libs, measured savings, the pruning hazard, why
  the messages reducer stays private.
- [`resume-minimums.md`](resume-minimums.md) — minimum durable record for
  continuing a thread. One checkpoint, which fields, when pending writes matter,
  what each durability mode costs.

Candidates:

- Saver integrations. First-party versus community, per-backend schema, which
  `BaseCheckpointSaver` methods each actually implements.
- Serde. `JsonPlusSerializer`, the msgpack path, `EncryptedSerializer`.
- Thread and namespace scoping. What partitions a series, what subgraphs do.
- Version pinning. Which checkpointer APIs moved, and when.

## Convention

Verified against a stated version. Checkpointer APIs moved across releases —
a note that does not name its versions is a note that will quietly go wrong.
