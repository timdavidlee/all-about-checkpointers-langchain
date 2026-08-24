# all-about-checkpointers-langchain

Docs and runnable snippets on LangChain / LangGraph checkpointing. Reference
collection, not a library. Nothing to install, nothing to import.

Written for engineers who already build on LangGraph and want the mechanism:
what gets persisted, when, keyed by what, and what breaks.

## Why

Checkpointing is the substrate under durable execution, human-in-the-loop
interrupts, time travel, and multi-turn memory. Docs cover each feature
separately. The shared machinery underneath — checkpoint tuples, thread scoping,
pending writes, channel versions — stays mostly implicit. This repo makes it
explicit.

## Scope

- Checkpoint anatomy. What a checkpoint tuple holds, what metadata rides along.
- Thread and namespace scoping. How IDs partition a series.
- Write path. When the graph flushes, what a superstep commits.
- Read path. Resume, `get_state`, `get_state_history`, replay from a checkpoint.
- `update_state` and forking. Editing history, branching a thread.
- Interrupts. What survives the pause, what the resume reconstructs.
- Conversational state. Holding a multi-turn thread in an explicit graph,
  without adopting a transcript as the state schema.
- Size and growth. What a checkpoint costs, what drives the cost, what a long
  thread does to it.
- Portability. Serializing a checkpoint out of one saver and into another.
- Saver implementations. In-memory, SQLite, Postgres. Tradeoffs, schemas, cost.
- Custom savers. `BaseCheckpointSaver` surface, sync/async pairs, serde.
- Gotchas. Each with a reproduction.

## Setup

uv manages the environment. Python 3.14 — the current stable release. CPython has
no LTS track, so "latest stable" is the pin, recorded in `.python-version`.

```bash
uv sync
```

Creates `.venv/`, installs from `uv.lock`, downloads the interpreter if missing.
Run anything with `uv run python <path>` — no activation step.

`pyproject.toml` is a dependency manifest, not a package. `[tool.uv] package =
false` keeps it that way.

## Layout

- `scenarios/` — end-to-end situations. Crash and resume, interrupt and approve,
  fork a thread. One directory each. See [scenarios/README.md](scenarios/README.md).
- `snippets/` — one file per concept, runnable with no args.
- `notes/` — prose on mechanism, with real captured output. See
  [notes/README.md](notes/README.md).
- `samples/` — dumped checkpoint payloads. One such directory beside whatever
  produced them, not a shared bucket. Tracked but not diffed: root
  `.gitattributes` marks anything under `samples/` generated, so git reports
  "Binary files differ" and GitHub collapses the hunk.

Scenario shows behavior under load. Snippet isolates one mechanism. Note explains
why.

## Index

**Scenarios**

- [`scenarios/sql-question-report`](scenarios/sql-question-report/) — analyst asks
  questions in English, approves or edits each generated query, gets a formatted
  report. Built twice — explicit `StateGraph` and LangChain v1 `create_agent` —
  on the same checkpointer and thread, to contrast what each persists. A JSON
  tool alongside the SQL one shows the same response stored as a typed dict in
  one variant and as serialized text in the other. Includes a
  50k-row growth probe ("top 100" and "top 10,000" differ by three orders of
  magnitude in stored bytes) and a third build that resolves follow-up questions
  from a five-key slot channel rather than a message list.

- [`scenarios/resume-after-restart`](scenarios/resume-after-restart/) — a
  question, rows back, process exits. A new process asks "which of those was
  lowest?" and answers it from restored state. Two restore paths: share the
  sqlite file, or serialize the checkpoint and `put` it into an empty
  `InMemorySaver`. A checkpoint written by one saver resumes under another.

**Snippets**

- [`snippets/delta_channel_growth.py`](snippets/delta_channel_growth.py) — same
  rows held, `operator.add` versus `DeltaChannel`. 27x bytes apart at 16 turns.
- [`snippets/trimming_vs_checkpoint_bytes.py`](snippets/trimming_vs_checkpoint_bytes.py)
  — one agent, three context strategies. Call-time trimming leaves stored bytes
  untouched; summarization that rewrites `messages` moves them, forward only.
- [`snippets/resume_from_one_checkpoint.py`](snippets/resume_from_one_checkpoint.py)
  — restore a thread from the latest checkpoint alone, then again with one field
  removed each time. Three outcomes: loud failure, no effect, silent data loss.
- [`snippets/pending_writes_on_resume.py`](snippets/pending_writes_on_resume.py)
  — a paused superstep's finished tasks live in `checkpoint_writes`. Drop them
  and a non-idempotent node runs twice, invisibly.

**Notes**

- [`notes/checkpoint-anatomy.md`](notes/checkpoint-anatomy.md) — every field of a
  checkpoint tuple, key by key. Three layers, seven payload keys, five metadata
  keys, the reserved channel names.
- [`notes/checkpoint-growth.md`](notes/checkpoint-growth.md) — what a checkpoint
  costs, what drives it, seven levers in order of leverage.
- [`notes/checkpoints-vs-agentcore-memory.md`](notes/checkpoints-vs-agentcore-memory.md)
  — checkpoint versus AWS AgentCore Memory. Why neither substitutes for the
  other, semantic/summary/user-preference/episodic mapped to their LangGraph
  counterparts, and the `langgraph-checkpoint-aws` gotchas.
- [`notes/context-trimming-and-checkpoints.md`](notes/context-trimming-and-checkpoints.md)
  — how trimming and summarization reach the checkpointer, and when they do not.
  Three placements, two outcomes, measured on one agent.
- [`notes/deepagents-summarization.md`](notes/deepagents-summarization.md) —
  how deepagents 0.7.8 handles chat and long multi-turn compaction. Four
  eviction layers, thresholds, and the design call that keeps `messages` intact
  — so compaction cuts prompt tokens but not checkpoint bytes.
- [`notes/delta-channel.md`](notes/delta-channel.md) — `DeltaChannel`, beta.
  Mechanism, ownership, measured savings, the pruning hazard.
- [`notes/resume-minimums.md`](notes/resume-minimums.md) — minimum durable record
  to continue a thread. Which fields, when pending writes matter, what each
  durability mode costs.

## Conventions

Snippets are standalone and duplicated on purpose. No shared helpers, no base
classes, no config. Read one file, understand one thing, run it.

Output is the lesson. Snippets print state transitions rather than asserting
quietly.

Versions matter. Checkpointer APIs shifted across LangGraph releases. Every
snippet declares the version it was run against.

No model calls. Nothing here needs an API key or a network. Where a scenario
needs text-to-SQL it uses a keyword table, and where it needs a chat model it
uses a hand-written `BaseChatModel` whose `_generate` returns a scripted
`AIMessage`. Everything downstream is real — the agent loop, tool execution,
middleware, interrupts, and every byte the checkpointer writes. Only the token
stream is substituted, which is what keeps runs reproducible and byte
comparisons exact. Swapping in a real model is documented in
[planner.py](scenarios/sql-question-report/planner.py) and changes nothing about
what gets persisted.

Ruff lints and formats. Run `uv run ruff check .` before committing.

See [CLAUDE.md](CLAUDE.md) for the full working conventions.
