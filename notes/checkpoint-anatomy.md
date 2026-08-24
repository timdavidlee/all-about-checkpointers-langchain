# Anatomy of a checkpoint

Verified against langgraph 1.2.11, langgraph-checkpoint 4.2.0,
langgraph-checkpoint-sqlite 3.1.1, Python 3.14. Checkpoint format `v=4`.

Three different things get called "the checkpoint". Separate them before
reading any key.

| Layer | What it is | Where it lives |
|---|---|---|
| Config | The address. How you ask for a checkpoint. | Passed in, not stored |
| `CheckpointTuple` | The envelope a saver returns. Five fields. | `get_tuple`, `list` |
| `Checkpoint` | The payload. Seven keys. | `tuple.checkpoint` |

## The address

```python
{"configurable": {"thread_id": ..., "checkpoint_ns": ..., "checkpoint_id": ...}}
```

`thread_id` — primary key. Scopes one series. Required whenever a checkpointer
is configured.

`checkpoint_ns` — subgraph namespace. `""` at the top level. Nested graphs join
with `|` (`NS_SEP`, `_internal/_constants.py:87`), so a child inside `plan`
inside `outer` is `outer|plan`. Every namespace keeps its own checkpoint series
under the same `thread_id`.

`checkpoint_id` — omit and you get the latest. Supply one and you address a
specific point. That single field is the whole time-travel and fork surface:
resume from an old id and the writes land as a sibling branch, original
untouched.

## The envelope

`CheckpointTuple`, `checkpoint/base/__init__.py:139`:

| Field | Holds |
|---|---|
| `config` | The address that resolved to this checkpoint. `checkpoint_id` filled in. |
| `checkpoint` | The payload. Below. |
| `metadata` | Provenance. Below. |
| `parent_config` | Address of the previous checkpoint. `None` at the root. |
| `pending_writes` | Finished-but-uncommitted task results. Below. |

`parent_config` is what makes the series a tree rather than a list. Walking it
is how `list()` reconstructs history (`base/__init__.py:642`), and how a fork
finds its lineage.

## The payload

Real one, thread `handoff-shipments` at step 1, from
[`scenarios/resume-after-restart/samples/checkpoint.json`](../scenarios/resume-after-restart/samples/checkpoint.json):

```json
{
  "channel_values": {
    "messages": [
      {
        "additional_kwargs": {},
        "content": "how many orders shipped by region last quarter?",
        "id": "4323489a-cc4d-40d7-b825-309e44abe397",
        "response_metadata": {},
        "type": "human"
      },
      {
        "additional_kwargs": {},
        "content": "1,253 orders across 4 regions: west 412, northeast 356, south 298, midwest 187.",
        "id": "df1760cd-3678-49ea-a13a-666649743db2",
        "invalid_tool_calls": [],
        "response_metadata": {},
        "tool_calls": [],
        "type": "ai"
      }
    ],
    "rows": [
      [
        "west",
        412
      ],
      [
        "northeast",
        356
      ],
      [
        "south",
        298
      ],
      [
        "midwest",
        187
      ]
    ],
    "turns": 1
  },
  "channel_versions": {
    "__start__": "00000000000000000000000000000002.0.4751918960792093",
    "branch:to:answer": "00000000000000000000000000000003.0.5704197884736818",
    "messages": "00000000000000000000000000000003.0.5704197884736818",
    "rows": "00000000000000000000000000000003.0.5704197884736818",
    "turns": "00000000000000000000000000000003.0.5704197884736818"
  },
  "id": "1f19f64f-738c-6c34-8001-04953b3fe650",
  "ts": "2026-08-24T02:39:01.843663+00:00",
  "updated_channels": [
    "messages",
    "rows",
    "turns"
  ],
  "v": 4,
  "versions_seen": {
    "__input__": {},
    "__start__": {
      "__start__": "00000000000000000000000000000001.0.2527053053811015"
    },
    "answer": {
      "branch:to:answer": "00000000000000000000000000000002.0.4751918960792093"
    }
  }
}
```

Seven keys. Two carry state, two drive the scheduler, three are bookkeeping.

### `v` — format version

`4` in this release. Set at `pregel/_checkpoint.py:23`.

Two traps. The `Checkpoint` docstring says "Currently `1`"; it is stale. And
`checkpoint/base/__init__.py:811` defines a *second* `LATEST_VERSION = 2`, in
the block marked deprecated. Neither is what gets written. Read
`pregel/_checkpoint.py`, not the docstring, not the base module.

Required on resume — dropping it raises `KeyError`. See
[resume-minimums.md](resume-minimums.md).

### `id` — the checkpoint id

UUIDv6. Unique and monotonically increasing, so a lexical sort is a chronological
sort. Same value as `config["configurable"]["checkpoint_id"]`. Changes every run;
that is the mechanism, not noise.

### `ts` — timestamp

ISO 8601, UTC. Display and audit. Nothing reads it on resume — removing it
resumes cleanly.

### `channel_values` — the state

Deserialized channel name → value. **Live channels only.** A channel that has
never been written is absent, and one whose value was consumed drops back out.
Absence is not emptiness; reading an unwritten channel raises `EmptyChannelError`
(`base/__init__.py:745`).

This is the whole snapshot. Not a delta — every superstep rewrites every live
channel, which is where the quadratic term in
[checkpoint-growth.md](checkpoint-growth.md) comes from.

Names you will see, all real from the sample dumps:

| Name | Meaning |
|---|---|
| `question`, `sql`, `turns`, `messages` | Your state schema. |
| `__start__` | Graph input, staged for one superstep. Live only on `source: "input"` checkpoints. |
| `branch:to:<node>` | Control channel. Written by an edge, means "run this node next". `graph/state.py:98`. |
| `__pregel_tasks` | Pending `Send` packets — dynamic fan-out. Where `pending_sends` went in `v=4`. |

The last one matters for anyone reading an old dump: `pending_sends` was a
top-level checkpoint key before `v=4` and is now a channel. `copy_checkpoint`
still copies it (`base/__init__.py:134`) for back-compat with pre-v4 payloads.

### `channel_versions` — current version per channel

Every channel the thread has *ever* written, with its current version string.

Format is `f"{next_v:032}.{next_h:016}"` (`checkpoint/memory/__init__.py:613`):
a 32-digit zero-padded counter, then `random.random()`. So
`00000000000000000000000000000003.0.5704197884736818` is counter `3`, suffix
`0.5704197884736818`. Only the counter is ever compared — the next version
parses `int(current.split(".")[0])` and adds one. The tail is never parsed; it
only makes two versions sharing a counter distinguishable as strings.

Strict superset of `channel_values`. Checked across the 52 checkpoints in the
two sample dumps — every live channel has a version, and some versions have no
live channel:

```
  violations of superset claim: 0
  dag step 2, versions-only channels: __start__, branch:to:plan, branch:to:review
```

Those three fired, were consumed, and left their version behind. That residue is
how the scheduler still knows they are current.

Versions are the saver's to define. `BaseCheckpointSaver.get_next_version`
(`base/__init__.py:692`) defaults to plain incrementing integers; the shipped
savers override it with the padded-string scheme. A custom saver may use int,
float, or str — the only contract is monotonic increase.

### `versions_seen` — the scheduler

Node name → channel name → the version that node last observed.

Join it against `channel_versions`: any node with a channel whose current
version exceeds its seen version is due to run. That comparison **is** the next
superstep. Everything else in the checkpoint is data; this pair is control.

Two pseudo-nodes appear alongside real ones. `__input__` (`_constants.py:7`)
tracks graph input and is normally `{}`. `__start__` tracks the entrypoint's
consumption of the input channel.

Both `channel_versions` and `versions_seen` are required on resume. Lose either
and there is no resume, only a restart.

### `updated_channels` — what this superstep committed

`["messages", "rows", "turns"]` above — every live channel, one node wrote all
three. Usually a subset; the rest of `channel_values` carried forward untouched.
Read the two together — the difference is the actual write, and the cheap way to
see a superstep's effect without diffing two full snapshots.

Optional on resume. Provenance, not control.

## Metadata

Sibling of the checkpoint in the envelope, not inside it. `CheckpointMetadata`,
`base/__init__.py:38`.

| Key | Meaning |
|---|---|
| `source` | `"input"` \| `"loop"` \| `"update"` \| `"fork"`. Who wrote it. |
| `step` | `-1` for the *first* input checkpoint, `0` for the first loop step, then up. Keeps counting across turns — the second turn's input checkpoint is not another `-1`. |
| `parents` | Namespace → checkpoint id, for subgraph lineage. `{}` at top level. |
| `run_id` | Set from `config["run_id"]` when one exists (`pregel/_algo.py:699`). Absent otherwise. |
| `counters_since_delta_snapshot` | Beta. Backs `DeltaChannel` — see [delta-channel.md](delta-channel.md). |

`source` distinguishes the four ways a checkpoint gets created, and `"update"`
versus `"fork"` is how you spot a hand-edited history. Both sample threads in
this repo are ordinary runs — `input` and `loop` only.

`step` is required on resume. `source` and `parents` are not.

### Metadata absorbs your config

`get_checkpoint_metadata` (`base/__init__.py:757`) merges scalar entries from
`config["metadata"]` and `config["configurable"]` into what gets stored — every
`str`, `int`, `bool`, or `float` that is not already a metadata key, not
prefixed `__`, and not in `EXCLUDED_METADATA_KEYS` (`base/__init__.py:797`:
`thread_id`, `checkpoint_id`, `checkpoint_ns`, `checkpoint_map`, and the five
`langgraph_*` keys).

Not hypothetical. The `create_agent` build in this repo never asks for it, and
its checkpoints carry an extra key that the hand-built `StateGraph` on the same
thread does not:

```
dag-thread-checkpoints.json      metadata keys: parents, source, step
agent-thread-checkpoints.json    metadata keys: ls_integration, parents, source, step
```

`ls_integration: langchain_create_agent`, injected by the library through
config. Consequence: anything scalar you thread through `configurable` for your
own purposes — a user id, a tenant, an environment tag — gets persisted on every
checkpoint of every superstep, forever. Cheap per row. Not free, and not
obviously opt-in.

## `pending_writes`

`list[tuple[task_id, channel, value]]`. Results from tasks that finished inside
a superstep that has not committed. Empty on a thread resting between turns;
populated whenever a superstep paused mid-flight.

Real pause, from
[`scenarios/sql-question-report/samples/dag-thread-checkpoints.json`](../scenarios/sql-question-report/samples/dag-thread-checkpoints.json)
at step 1, values truncated for width:

```
  task_id   channel             value
  00000000  __resume__          'SELECT region, ROUND(SUM(amount), 2) AS total\nFROM o…'
  6708f88a  __resume__          ['SELECT region, ROUND(SUM(amount), 2) AS total\nFRO…']
  6708f88a  __interrupt__       [{'id': '664065756cb5721f69690ea17a0e7920', 'value': …}]
  6708f88a  sql                 'SELECT region, ROUND(SUM(amount), 2) AS total\nFROM o…'
  6708f88a  branch:to:execute   None
```

Two task ids. `6708f88a…` is the paused task: the interrupt it raised, the
resume value recorded against it, the state it wrote, the edge it opened.
`00000000…` is `NULL_TASK_ID` (`_constants.py:93`), the sentinel used when a
value arrives from outside the graph — here the approved SQL supplied by
`Command(resume=...)` — rather than from a task.

One superstep, five writes, two owners. Replaying them all under a single task
id re-runs work that already completed.

Channels here that never appear in `channel_values`:

| Channel | Meaning |
|---|---|
| `__interrupt__` | A dynamic `interrupt()` fired. Payload is the interrupt list. |
| `__resume__` | Value supplied to continue past an interrupt. |
| `__error__` | Node raised. |
| `__scheduled__` | Task dispatched, not yet done. |
| `__no_writes__` | Node ran and wrote nothing. Distinguishes "no-op" from "never ran". |

The first four map to negative slots in `WRITES_IDX_MAP`
(`base/__init__.py:795`) so they cannot collide with a task's real writes, which
index from zero.

Pending writes are part of the durable record, not an optimization. Drop them
and a finished non-idempotent task re-runs on resume, silently — the
reproduction is in [resume-minimums.md](resume-minimums.md).

## Reading a dump

Order that gets you oriented fastest:

1. `metadata.step` and `metadata.source` — where and why.
2. `updated_channels` — what this superstep actually did.
3. `channel_values` — everything live, including the control channels.
4. `pending_writes` — empty means rest, non-empty means mid-superstep.
5. `versions_seen` against `channel_versions` — only if you need to know what
   runs next.

Skip `id`, `ts`, and the version suffixes on a first pass. They change every run
by design.

## Summary

| Key | Layer | Required to resume | Role |
|---|---|---|---|
| `thread_id` | config | yes | Scopes the series |
| `checkpoint_ns` | config | yes, defaults to `""` | Subgraph partition |
| `checkpoint_id` | config | no | Addresses a point; fork and replay |
| `parent_config` | envelope | no | Lineage; makes the series a tree |
| `pending_writes` | envelope | if paused | Uncommitted task results |
| `v` | checkpoint | yes | Format version, `4` |
| `channel_values` | checkpoint | yes, all of it | The state |
| `channel_versions` | checkpoint | yes | Half the scheduler |
| `versions_seen` | checkpoint | yes | Other half |
| `id` | checkpoint | no | Sortable identity |
| `ts` | checkpoint | no | Display |
| `updated_channels` | checkpoint | no | What committed |
| `metadata.step` | metadata | yes | Loop position |
| `metadata.source` | metadata | no | Provenance |
| `metadata.parents` | metadata | no | Subgraph lineage |
