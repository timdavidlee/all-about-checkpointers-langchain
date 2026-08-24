# Checkpoints vs. AWS AgentCore Memory

Verified against langgraph 1.2.11, langgraph-checkpoint 4.2.0, and
langgraph-checkpoint-aws 1.2.2. The AWS side is read, not run — every claim
about `AgentCoreMemorySaver` / `AgentCoreMemoryStore` comes from installed
package source, everything about the service from AgentCore docs as of
2026-08. No numbers here. The other notes measure; this one maps.

## The confusion worth killing first

AgentCore names its two tiers **short-term memory** (raw events) and
**long-term memory** (extracted records). LangGraph has a checkpointer and a
store. The obvious map:

```
checkpointer  ->  short-term memory
store         ->  long-term memory
```

Half right, and the wrong half matters.

A checkpoint is not conversation history. It is execution state. Channel
values, channel versions, `versions_seen`, pending writes, which node runs
next. See [`checkpoint-anatomy.md`](checkpoint-anatomy.md). An AgentCore event
is a text payload with a role.

The transcript is the intersection, not the equivalence. Everything a
checkpoint holds *besides* the transcript is what makes resume work, and none
of it has a counterpart on the memory side.

## Different question each

| | checkpointer | AgentCore Memory |
|---|---|---|
| Question answered | what was this graph doing when it stopped | what do we know about this actor |
| Unit | checkpoint tuple, one per superstep | event (raw), memory record (extracted) |
| Scope key | `thread_id` + `checkpoint_ns` | `actorId` + `sessionId`, plus strategy namespace |
| Written by | the runtime, every superstep | your code, via `CreateEvent` |
| Write timing | synchronous, before the next node | event sync; extraction async, background |
| Fidelity | lossless, byte-exact, deterministic | lossy by design, LLM-extracted, consolidated |
| Read | `get_state`, `get_state_history`, resume | `ListEvents` (raw), `RetrieveMemoryRecords` (semantic) |
| Cross-thread | no. thread-scoped by construction | yes. that is the point |
| Growth | full snapshot per superstep, quadratic on accumulating channels | bounded record set per namespace |

Neither substitutes for the other. A memory record cannot resume a paused
superstep. A checkpoint cannot answer "what does this user prefer" across
threads — it is not indexed, not extracted, and not visible from another
`thread_id`.

## Why memory cannot resume

Restore a thread from events alone and you get message text back. You do not
get:

- **pending writes** — a superstep's finished tasks. Drop them and a
  non-idempotent node re-runs. Reproduced in
  [`snippets/pending_writes_on_resume.py`](../snippets/pending_writes_on_resume.py).
- **channel versions / `versions_seen`** — which node has seen which update.
  Drop them and the scheduler picks the wrong next task.
- **non-message channels** — scratchpads, slot state, tool caches. An
  extraction strategy reads conversation, not your state schema.

Minimum durable record is in [`resume-minimums.md`](resume-minimums.md). It is
strictly more than a transcript.

## Why checkpoints cannot personalize

Inverse asymmetry. Checkpoint writes are exact and synchronous; memory records
are derived, asynchronous, and rewritten by consolidation. Extraction runs an
LLM over events after the fact, then decides whether to create a record or
merge into an existing one. Same input twice does not guarantee the same
record set.

That non-determinism is the feature. It is also why a memory record is never a
durability primitive — nothing that must survive a crash exactly should live
only there.

## The strategies, mapped

AgentCore built-ins, with the config key from `CreateMemory`:

| strategy | key | extracts | nearest LangGraph-side equivalent |
|---|---|---|---|
| Semantic | `semanticMemoryStrategy` | facts, entities, knowledge | store + your own extractor. Nothing built in. |
| User preference | `userPreferenceMemoryStrategy` | preferences, style, choices. `USER`/`ASSISTANT` roles only | store namespace keyed by user. Hand-rolled. |
| Summary | `summaryMemoryStrategy` | running per-session summary | `SummarizationMiddleware` — but that writes back to `messages`, which the strategy does not. See [`context-trimming-and-checkpoints.md`](context-trimming-and-checkpoints.md). |
| Episodic | `episodicMemoryStrategy` | complete episodes — situation, intent, assessment, justification — plus cross-episode *reflections* | nothing |

Default user-preference namespace is
`/strategy/{memoryStrategyId}/actors/{actorId}/`. Episodic namespaces are
chosen at create time, at strategy, actor, or session level; reflection
namespaces must match the episode pattern but may be less nested — which means
reflections can span actors. AWS flags the privacy implication in its own docs.

The summary row is the sharpest contrast. `SummarizationMiddleware` shrinks the
checkpoint because it is a state write; the AgentCore summary strategy leaves
`messages` untouched and puts the summary somewhere else entirely. Same idea,
opposite effect on stored bytes. Structurally that is the deepagents pattern —
derived view, raw list intact — see
[`deepagents-summarization.md`](deepagents-summarization.md).

The episodic row is the interesting one. `get_state_history` already *is* an
episode log: every superstep, every tool call, every outcome, lossless and
ordered. Nothing reads it that way. AgentCore's episodic strategy is the same
material, extracted and indexed for semantic retrieval, and lossy. Lossless log
you replay linearly, versus lossy log you query. The gap on the LangGraph side
is not storage — it is that nobody mines the history that is already there.

## The integration

`langgraph-checkpoint-aws` 1.2.2 ships both roles against one memory resource:

- `AgentCoreMemorySaver` — a `BaseCheckpointSaver`. Persists checkpoints as
  serialized **blob** events. `put_writes` present, so pending writes survive.
- `AgentCoreMemoryStore` — a `BaseStore`. `put` writes a **conversational**
  event; `search` calls `RetrieveMemoryRecords`.

Blob events for the checkpointer is the load-bearing detail. The saver
sidesteps extraction entirely — opaque bytes, no strategy touches them. The
store writes conversational payloads precisely so strategies do.

Same `memory_id` can back both. Then one AgentCore resource holds the exact
execution state and the fuzzy derived knowledge, in separate event types.

## Gotchas, all from 1.2.2 source

**`actor_id` is a required config key.** `{"configurable": {"thread_id": ...}}`
alone fails. `thread_id` maps to `sessionId`. A config that runs on
`SqliteSaver` does not run here unchanged — the portability of a checkpoint
across savers (shown in
[`scenarios/resume-after-restart`](../scenarios/resume-after-restart/)) does not
extend to the config that addresses it.

**No `get_delta_channel_history`.** Grep the package: zero hits on `delta`. A
`DeltaChannel` thread reconstructs **empty**, no error. Exactly the third-party
saver hazard in [`delta-channel.md`](delta-channel.md).

**The store is not a KV store.** Four constraints, each raised or logged in
`_handle_put`:

- namespace must be a 2-tuple, exactly `(actor_id, session_id)`
- value must be `{"message": <BaseMessage>}` — arbitrary dicts raise
- `put(..., None)` does not delete. Logs `Delete operations not supported` and
  returns
- `ListNamespacesOp` returns `[]`; `abatch` raises `NotImplementedError`

That last one bites: an async graph with this store fails at runtime, not at
compile.

**Put namespace and search namespace are different spaces.** You `put` under
`(actor_id, session_id)`. You `search` under a strategy namespace like
`("preferences", actor_id)` — joined with `/` and sent as `namespacePath`, or
as an exact `namespace` when `hierarchical_search=False`. Writing and reading
at the same tuple is a bug, not a round trip.

**Extraction is eventually consistent.** Write a preference, search for it in
the same turn, expect to miss. Consolidation runs in the background; episodic
records wait for episode completion, so they lag furthest.

**Reads page events.** `get_tuple` pulls events via `ListEvents` and rebuilds —
`max_results` defaults to 100, `limit` bounds events parsed. Not a keyed row
fetch. Read cost tracks thread length.

**Deleting the thread may not delete what was extracted from it.** Events and
records have separate lifecycles; `delete_thread` addresses events. Verify
before relying on it for erasure.

## Choosing

- Resume mid-run, interrupt/approve, time travel, durable execution →
  checkpointer. Memory records cannot do it.
- Recall across threads, personalization, learned preferences → memory, via a
  store. The checkpointer cannot do it.
- Both → both, one memory resource, two event types.

Cost shapes differ too. Checkpoint bytes grow with thread length, quadratically
on accumulating channels ([`checkpoint-growth.md`](checkpoint-growth.md)).
Memory records stay bounded per namespace, but every event pays extraction —
LLM calls on the write path, just deferred off it.
