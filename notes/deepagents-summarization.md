# deepagents: chat and long-conversation compaction

Verified against deepagents 0.7.8 (PyPI, source read directly), langchain
1.3.16, langgraph 1.2.11. Python 3.14.

Off-topic on its face — deepagents is not a checkpointer. It belongs here
because its compaction design is a checkpointing decision, and it goes the
opposite way from LangChain's own. Compaction that rewrites `messages` shrinks
the checkpoint. deepagents' does not. See [Cost](#cost).

Short answer to "does it handle this at all": yes, on by default, and in more
layers than one.

## Chat

deepagents has no chat memory of its own.

`create_deep_agent(checkpointer=...)` passes straight through to
`create_agent`. Multi-turn is thread-scoped `messages` in the checkpointer, same
as any other LangGraph agent. Nothing in the library holds a transcript across
threads.

`MemoryMiddleware` is not that. It loads AGENTS.md files into the system prompt.
Always-on project context, not conversation.

One thing does differ. `DeepAgentState`, in `graph.py`:

```python
class DeepAgentState(AgentState):
    messages: Required[Annotated[
        list[AnyMessage],
        DeltaChannel(_messages_delta_reducer, snapshot_frequency=50),
    ]]
```

`DeltaChannel` on messages, by default, at `snapshot_frequency=50` — twenty
times tighter than the langgraph default of 1000. Mechanism and the pruning
hazard in [`delta-channel.md`](delta-channel.md).

deepagents ships its own copy of the reducer (`_messages_delta_reducer`),
adapted from langgraph PR #7729. It drops the upstream `BaseMessageChunk`
coercion — deepagents never writes chunks to the channel. Otherwise identical
contract: dedup by id, tombstone on `RemoveMessage`, reset on
`REMOVE_ALL_MESSAGES`.

## Compaction, four layers

Distinct mechanisms, different thresholds, all shipped. In firing order by size:

1. **Tool-result eviction.** `FilesystemMiddleware`, per tool call. Result over
   `tool_token_limit_before_evict` (default 20000) is written to the backend and
   replaced by a stub plus a head+tail preview (5 lines each). Human messages
   too, at `human_message_token_limit_before_evict` (default 50000). Char budget
   is `4 * token_limit` — a fixed chars-per-token approximation, not a count.
2. **Tool-arg truncation.** Pre-summarization. Clips oversized args on old
   messages, often reclaiming enough to skip step 3.
3. **Summarization.** LLM summary of the old span, full history offloaded to a
   file.
4. **Overflow clip.** Reactive. Only on `ContextOverflowError`.

Plus subagents, which are context isolation rather than compaction — each gets
its own summarization middleware and its own history file.

## What is registered by default

`create_deep_agent` appends `create_summarization_middleware(model, backend)` to
the main stack, to the general-purpose subagent, and to every inline subagent.
Automatic compaction is on unless you exclude it.

The `compact_conversation` tool is **not** on by default. Opt in:

```python
agent = create_deep_agent(
    model=model,
    middleware=[create_summarization_tool_middleware(model, StateBackend())],
)
```

## Thresholds

`compute_summarization_defaults(model)` branches on whether the model profile
exposes `max_input_tokens`.

| | profile present | no profile |
|---|---|---|
| `trigger` | `("fraction", 0.85)` | `("tokens", 170000)` |
| `keep` | `("fraction", 0.10)` | `("messages", 6)` |
| arg-truncate `trigger` | `("fraction", 0.85)` | `("messages", 20)` |
| arg-truncate `keep` | `("fraction", 0.10)` | `("messages", 20)` |

`trigger` composes: a tuple is one threshold, a dict ANDs its keys, a list ORs
its items.

Constructing `SummarizationMiddleware` directly gets neither column —
`keep` falls back to `("messages", 20)`, `trigger` to `None`, arg truncation
off. The defaults live in the factory, not the class.

## The pass

`wrap_model_call`, in order:

1. `_get_effective_messages` — rebuild the view from the last event (below).
2. Count tokens once. Includes the system message, and tool schemas when the
   counter accepts a `tools=` kwarg. Signature is introspected at construction,
   not probed per call; a counter with no readable signature is probed and only
   there is a `TypeError` swallowed.
3. `_truncate_args`. Messages before the keep cutoff only. String args over
   `max_length` (default 2000) become `value[:20] + "...(argument truncated)"`.
4. Recount if step 3 changed anything. `_should_summarize`.
5. Under threshold → call the model, done. **On `ContextOverflowError`, fall
   into summarization and retry.** The provider's rejection is a trigger.
6. `_determine_cutoff_index`. `<= 0` → nothing to compact, call the model.
7. Partition into `messages_to_summarize` / `preserved_messages`.
8. Overflow path only: `_clip_overflow_tail` on the trailing `ToolMessage`
   batch. A `read_file` result is head-sliced with a pointer back to its own
   path — no new write, the file already exists. Anything else is offloaded to
   `/large_tool_results/{tool_call_id}`.
9. `_offload_inline_media`. Base64 `data:` blocks in the evicted span decode to
   files under `<artifacts_root>/conversation_history/media/`, replaced inline
   by `<image url="..." />`. Keeps the history file text-only. The default
   summary prompt carries an addendum telling the model these tags are real
   context and to preserve them.
10. Session id. `_summarization_session_id`, `session_<uuid4 hex>`, generated
    once and persisted so later turns append to one file. Scoped per graph
    invocation — parallel subagents never share a history file.
11. Offload. Read-modify-write of
    `<artifacts_root>/conversation_history/{session_id}.md`, appending a
    `## Summarized at {iso8601}` section holding
    `get_buffer_string(msgs, format="xml")`. Prior summary messages are filtered
    out first, so chained compaction does not re-store them.
12. Summarize. Result becomes a `HumanMessage` with
    `additional_kwargs={"lc_source": "summarization"}` whose body names the
    offload path so the agent can `read_file` it back.
13. Call the model with `[summary, *preserved]`. Return an
    `ExtendedModelResponse` carrying `Command(update={...})`.

Offload failure is non-fatal. `file_path=None`, a logged error and a
`warnings.warn`, summary still generated — but with no recovery pointer in it.
The older messages are then unreachable in the prompt.

## Non-mutating state — the interesting part

LangChain's `SummarizationMiddleware` compacts from `before_model` and rewrites
the channel with `RemoveMessage(id=REMOVE_ALL_MESSAGES)`. The old messages are
gone from state.

deepagents does not touch `state["messages"]`. It writes a private key:

```python
class SummarizationEvent(TypedDict):
    cutoff_index: int
    summary_message: HumanMessage
    file_path: str | None
```

The prompt the model sees is derived, every call:

```python
[event["summary_message"], *messages[event["cutoff_index"]:]]
```

Chaining: a second compaction's cutoff is `prior_cutoff + effective_cutoff - 1`.
The `-1` discounts the summary message sitting at effective index 0, which has
no counterpart in state.

Consequences:

- Raw log survives for replay, evals, and time travel. A checkpoint from
  mid-conversation still holds every original message.
- Auto-summarization and the `compact_conversation` tool share one key, so they
  interoperate instead of fighting.
- Malformed or out-of-bounds events degrade to logged warnings and the
  uncompacted list, not a crash.

The one exception: the overflow path *does* write `messages`, because clipping
the tail replaces `ToolMessage` content with stubs.

## Cost

`_summarization_event` is annotated `PrivateStateAttr`, which is
`OmitFromSchema(input=True, output=True)` — schema visibility only. Not
`EphemeralValue` (compare `jump_to`, which is annotated with both). It is a
persisted channel.

So:

- Compaction cuts **prompt** tokens. It does not cut checkpoint bytes.
- The checkpoint holds the full message list *plus* a copy of the summary text.
- `messages` is a `DeltaChannel` and pays incrementally. `_summarization_event`
  is not — it is a `LastValue` rewritten in full on every superstep that writes
  it, carrying the whole summary body each time.

Net: a long deepagents thread grows its checkpoint roughly as it would with no
compaction at all, plus the summaries. Levers that actually move stored bytes
are in [`checkpoint-growth.md`](checkpoint-growth.md).

## compact_conversation

`SummarizationToolMiddleware`. No arguments. Never fires on its own — the model
calls it, or a UI does (the deepagents CLI wires a slash command to it).

Gated by `_is_eligible_for_compaction`: usage must reach ~50% of the configured
auto trigger (`max(1, int(value * 0.5))`, per clause). Below that the call
returns "nothing to compact" instead of compacting. Uses reported usage
metadata where available rather than the estimating counter.

Its optional `system_prompt` is a nudge appended to the system message. Pass
`None` and the tool stays registered but undiscovered.

## Two places the code and the docstrings disagree

Both verified by reading 0.7.8, not inferred.

- `TruncateArgsSettings` documents `execute` output as a typical target. The
  truncation loop matches `tool_call["name"] in {"write_file", "edit_file"}`
  only. `execute` args are never truncated.
- `SummarizationMiddleware.__init__` defaults `trim_tokens_to_summarize` to
  4000. `create_summarization_middleware` — the path `create_deep_agent` takes —
  defaults it to `None`, and LangChain reads `None` as "do not trim". Under
  `create_deep_agent` the entire evicted span goes into the summary prompt. On a
  large eviction that is a big call, and it is the opposite of what the class
  docstring implies.

## Reading it yourself

```bash
uv pip install --target /tmp/deepagents --no-deps deepagents==0.7.8
```

Files that matter: `middleware/summarization.py` (2154 lines, the whole
mechanism), `_messages_reducer.py`, `middleware/_message_eviction.py`,
`middleware/_overflow_clip.py`, and the stack assembly in `graph.py`.

No snippet accompanies this note. deepagents is not a repo dependency and every
path here needs a real model call to exercise, which the
[no-model-calls rule](../README.md#conventions) rules out. Claims above come
from reading 0.7.8 source, not from a run.
