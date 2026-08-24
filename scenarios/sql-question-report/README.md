# sql-question-report

Analyst asks questions in English. Graph drafts SQL. Human approves or edits the
SQL. Query runs against SQLite. Accumulated answers come back as a formatted
report.

Built twice, same behavior, same checkpointer, same thread:

- `dag/` — explicit `StateGraph`, hand-written nodes, declared state schema.
- `agent/` — `create_agent` from LangChain v1, tool-calling loop, `AgentState`.

A third build, `conversation/`, answers a question the pairing raises: what does
an explicit DAG give up on follow-up questions, and what does closing that gap
cost? See below.

Point of the pairing: identical user-visible behavior, materially different
checkpoint contents. Run both, diff the two `output.txt`.

## Run

No arguments, no API key, no network. From this directory:

```bash
uv run python dag/run.py
```

```bash
uv run python agent/run.py
```

Deps come from the repo-root `pyproject.toml`; `uv sync` once at the root is the
only setup. Verified against langgraph 1.2.11, langgraph-checkpoint 4.2.0,
langchain 1.3.16, Python 3.14.3.

Artifacts land in `_run/` — the sales DB and one checkpoint DB per variant.
Gitignored. Captured runs are in `dag/output.txt` and `agent/output.txt`.

Then dump the checkpoint series to JSON:

```bash
uv run python dump_checkpoints.py
```

Writes `samples/`, reading whichever `_run/` DBs exist.

Probe what makes a checkpoint grow — seeds its own tables, does not touch the
drivers' DBs:

```bash
uv run python growth_check.py
```

Run one three-turn conversation through all three variants:

```bash
uv run python conversation/run.py
```

## What it exercises

**Thread continuity across separate invocations.** Each question is its own
`invoke` with a fresh input. Nothing in the driver carries state between calls.
Turn 3 knows about turns 1 and 2 only because the checkpointer restored the
thread. Watch `turns durable so far` climb in the DAG variant, `messages
durable so far` in the agent variant.

**Interrupt as a durability boundary.** Both variants pause for approval before
any SQL executes. At the pause the drafted SQL is already committed — kill the
process at the gate and resume still works. Watch `next node while paused`.

**Approved value, not drafted value.** Turn 2 is resumed with edited SQL. The
checkpoint records what ran. The draft survives only in the older checkpoint.

**Report as a read of accumulated state.** Nothing recomputes. The report is
assembled from what the checkpointer already holds.

**History is queryable.** 21 checkpoints per thread in both variants. Each has a
step number, a source, and a next-node set — enough to replay or fork from any
point.

## Where the two diverge

| | `dag/` | `agent/` |
|---|---|---|
| State schema | Yours. `turns` is a typed list under an `operator.add` reducer. | Framework's. `AgentState.messages` under `add_messages`. |
| What a checkpoint holds | Question, SQL, columns, rows, accumulated turns. | A message list. Tool calls and results as messages. |
| Approval gate | A `review` node calling `interrupt()` directly. | `HumanInTheLoopMiddleware`, same `interrupt()` underneath. |
| Resume payload | `Command(resume="<sql>")` — whatever the node expects. | `Command(resume={"decisions": [{"type": "edit", ...}]})` — a fixed contract. |
| Node names in history | `plan`, `review`, `execute`, `record`, `report`. | `model`, `tools`, `HumanInTheLoopMiddleware.after_model`. |
| Rebuilding the report | Read the `turns` channel. | Pair `tool_calls` to `ToolMessage`s by id. |
| Out-of-band data (the DB path) | A state channel. Checkpointed with everything else. | Module global. A tool signature only takes model-supplied args, so it never enters state. |

Both write 21 checkpoints for the same three questions. Same count, different
payloads — step boundaries fall in different places because the node graphs
differ, not because one persists more eagerly.

Serialized, the DAG thread is 99 KB and the
agent thread is 127 KB — 28% more bytes for identical answers, because the
durable record is a transcript rather than a typed row. Both dumps are in
[`samples/`](samples/).

Cost of the agent variant: the durable record is a transcript. Reconstructing
"question 2 ran this SQL and got these rows" means re-parsing messages, and the
DB path could not live in state at all. Cost of the DAG variant: you write the
plan/review/execute/record wiring by hand, and the report turn needs a sentinel
question to route on.

## What grows a checkpoint

`growth_check.py` seeds up to 50,000 orders and pushes probe queries through
`dag/typed_state_graph.py` unmodified — the review gate takes its resume value as
the SQL to
run, so no planner change is needed. Real output:

```
A. table size grows, query stays an aggregate
   table rows    data db   result  ckpts  serialized    ckpt db
        1,000    52.0 KB        4      6      8.8 KB    32.0 KB
       10,000   444.0 KB        4      6      8.8 KB    32.0 KB
       50,000     2.2 MB        4      6      8.8 KB    32.0 KB
```

Table grew 50x. Checkpoint payload did not move one byte. Rows a query *scans*
are invisible to the checkpointer. Only what a node returns into state is
durable, and the aggregate returns four rows either way.

```
B. one 50k table, the question decides the result size
   question                        rows  ckpts  serialized    ckpt db  bytes/row
   which order was largest?           1      6      8.5 KB    32.0 KB      8,726
   top 100 orders by amount         100      6     27.4 KB    56.0 KB        281
   show me the top 10,000        10,000      6      1.9 MB     1.9 MB        198
   give me every order           50,000      6      9.4 MB     9.5 MB        198
```

Same table, same graph, same six checkpoints per turn. Three orders of magnitude
in stored bytes, decided entirely by how many rows the answer carries. "top 100"
and "top 10,000" are a phrasing difference to the analyst and an architectural
one to the checkpointer.

Read `bytes/row` as two regimes. 8.7 KB for a single row is fixed overhead —
schema, config, metadata, pending writes, amortized over nothing. It settles at
~198 bytes/row once the result dominates.

```
C. "show me the top 10,000" three times, one thread
   turn  rows held  ckpts  serialized    ckpt db  vs turn 1
      1     10,000      6      1.9 MB     2.1 MB       1.0x
      2     20,000     12      7.6 MB     8.6 MB       4.0x
      3     30,000     18     15.5 MB    18.7 MB       8.2x
```

Three turns, 8.2x the bytes. Two multipliers stack. `turns` accumulates under its
`operator.add` reducer, so turn 3 holds all 30,000 rows. And a checkpoint stores
full channel values, not deltas — each of the six supersteps in a turn rewrites
every live channel, including the copy of `rows` and the whole of `turns`.

Same thread, one analyst, three questions: 18.7 MB on disk. Nothing crashed,
nothing warned.

### What to do about it

Keep bulk results out of state. Checkpoint the handle — SQL, row count, a
digest, the first few rows — and re-run the query when the report needs it. The
DAG variant makes this a one-line change in `record`, because the state schema is
yours to shape.

The agent variant cannot. A tool returns its result into the message list, the
message list *is* the state, and 10,000 rows of `ToolMessage` content are durable
the moment the tool returns. Trimming means a message-trimming middleware, after
the bytes are already written.

Neither number is a LangGraph defect. A checkpoint is a full state snapshot by
definition — that is what makes resume and time travel work. The cost is
proportional to what you decided state should hold.

## Multi-turn conversation in a DAG

Both original variants already span turns — the checkpointer restores the thread,
so turn 3 sees turns 1 and 2. Spanning turns is not the same as holding a
conversation. A follow-up needs a *referent*:

```
   T1  What were total sales by region in 2024?
   T2  What about just the west?
   T3  And which products there?
```

The agent variant resolves these for free. The transcript is the state, the model
reads it, "there" finds its antecedent. The DAG variant plans from one question
at a time and has nothing to bind to.

`conversation/` closes the gap without adopting a transcript. `focus` is a slot
table — metric, dimension, region, product, year — overwritten each turn. A
follow-up states the slots it changes; every slot it does not mention inherits
from the checkpoint. Dialogue-state filling, five keys wide.

`conversation/run.py` runs the same three turns through all three, with B and C
sharing one resolution function so the only variable is where the memory lives.

**A. stateless DAG** — does not fail loudly:

```
   T2  SELECT 'no plan for that question' AS answer
       -> 1 row(s)   ** referent lost — no keyword matched **
   T3  SELECT product, ROUND(SUM(amount), 2) AS revenue
         FROM orders GROUP BY product ORDER BY revenue DESC LIMIT 1
       -> 1 row(s)   ** answered globally: 'there' dropped **
```

T3 is the dangerous one. No error, no empty result — a confident answer to a
question nobody asked. "West, 2024" silently became "all regions, all years".

**C. slot DAG** — same turns, referents held:

```
   T2  ... WHERE region = 'west' AND order_date LIKE '2024%' GROUP BY region
       stated=region  inherited=metric,dimension,year
   T3  ... WHERE region = 'west' AND order_date LIKE '2024%' GROUP BY product
       stated=dimension  inherited=metric,region,year
```

B produces byte-identical SQL by replaying the message list instead.

### What it costs

```
   variant               T3 correct  ckpts  serialized   per turn
   A stateless DAG               no     18     42.2 KB    14.1 KB
   B transcript agent           yes     15     41.6 KB    13.9 KB
   C slot DAG                   yes     18     36.4 KB    12.1 KB
```

At three turns the two working variants are within 12% of each other. Nothing
here argues for either. Extend the conversation:

```
   turns    B total    B/turn    C total    C/turn   ratio
       3    41.6 KB   13.8 KB    36.5 KB   12.2 KB    1.1x
       6   137.3 KB   22.9 KB    88.2 KB   14.7 KB    1.6x
      12   489.2 KB   40.8 KB   225.7 KB   18.8 KB    2.2x
      24     1.8 MB   76.4 KB   635.5 KB   26.5 KB    2.9x
```

Both climb, because a checkpoint stores full channel values and every superstep
rewrites whatever channel accumulates — turn N pays for turns 1..N again. The
difference is what accumulates. B rewrites the whole transcript; C rewrites
`digest`, one row per turn holding a question, its SQL, and a row count.

C is not flat, and the run says so. Cap `digest` at the last few turns and it
becomes flat, because `focus` is already O(1). That option is only available
because the state schema is yours. Trimming a message list is possible too, but
it discards the referents the message list exists to hold.

### Why "pseudo"

The slot table only resolves references you designed for. Three that break it,
listed at the bottom of `conversation/slot_filling_graph.py`:

- *"compare that to last year"* — needs the previous **result**, not the previous
  question. No rows are carried across turns.
- *"no, I meant east"* — reads as a new filter, not a correction. Undo lives in
  checkpoint history, not in slots.
- *"who approved that one?"* — an unmodelled slot. A transcript would carry it.

That is the real trade. Slots are bounded, inspectable, and cheap, and every
referent they support is one you anticipated. A transcript is unbounded and
open-ended, and resolves references you never thought about. Pick per the
conversation you expect, not per the framework.

## Files

- `db.py` — seeds `orders`, runs read-only queries. Fixture, not the lesson.
  Ten curated rows by default; `n_orders=` pads with seeded synthetic rows.
- `planner.py` — deterministic question→SQL table shared by both variants, plus
  the swap-in for a real model.
- `dag/typed_state_graph.py`, `dag/run.py`, `dag/output.txt`
- `agent/scripted_model.py`, `agent/agent.py`, `agent/run.py`, `agent/output.txt`
- `dump_checkpoints.py` — serializes a thread's whole checkpoint series to
  JSON. Run after either driver.
- `growth_check.py` — seeds a 50k-row table, measures what moves checkpoint size.
- `conversation/slot_filling_graph.py`, `conversation/transcript_agent.py`,
  `conversation/run.py`, `conversation/output.txt` — the follow-up
  question build and the three-way comparison.
- `samples/` — the dumped payloads. Tracked, not diffed. See
  [samples/README.md](samples/README.md).

The model is a stand-in on purpose. Real generation adds nondeterminism and an
API key, and changes nothing about what the checkpointer stores. `planner.py`
documents the swap.
