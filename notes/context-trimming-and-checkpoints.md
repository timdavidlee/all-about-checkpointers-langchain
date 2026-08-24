# Context trimming, summarization, and what gets stored

Verified against langchain 1.3.16, langgraph 1.2.11, langgraph-checkpoint 4.2.0,
langgraph-checkpoint-sqlite 3.1.1, Python 3.14.

## The rule

The checkpointer stores **state**, not the prompt. Trimming reaches the
checkpointer exactly when it is a state write, and not otherwise.

Three placements, two outcomes.

| placement | mechanism | checkpoint |
|---|---|---|
| prompt-time | edit a copy of the message list on the way to the model | unchanged |
| state write | return `messages` from a node or middleware hook | shrinks, forward only |
| derived view | keep raw `messages`, persist a cutoff + summary, rebuild the prompt each call | grows — full list *plus* the summary |

Prompt-time covers `trim_messages` inside a prompt builder, and
`ContextEditingMiddleware`. Its `wrap_model_call` deepcopies before editing and
hands the copy to the handler — `context_editing.py:250`:

```python
edited_messages = deepcopy(list(request.messages))
for edit in self.edits:
    edit.apply(edited_messages, count_tokens=count_tokens)
return handler(request.override(messages=edited_messages))
```

No channel write anywhere in that path. The model sees less. The thread stores
the same bytes it would have stored with no middleware at all.

State write covers `SummarizationMiddleware`. Its `before_model` returns an
update — `summarization.py:430`:

```python
return {
    "messages": [
        RemoveMessage(id=REMOVE_ALL_MESSAGES),
        *new_messages,
        *preserved_messages,
    ]
}
```

`add_messages` sees the sentinel, resets the channel, appends summary + tail.
The superstep after that commits the short list.

Derived view covers deepagents 0.7.8, which persists a private
`_summarization_event` and rebuilds `[summary, *messages[cutoff:]]` per call.
Prompt shrinks, `messages` never does. See
[`deepagents-summarization.md`](deepagents-summarization.md).

## Measured

From [`snippets/trimming_vs_checkpoint_bytes.py`](../snippets/trimming_vs_checkpoint_bytes.py).
Same agent, same eight turns, one tool call per turn, 40 rows per result. Both
middlewares fire at the same 2500-token threshold.

```
  8 turns, one tool call each, 40 rows per result, one thread

  mode           prompt msgs  state msgs  peak msgs  ckpts   serialized
  none                    31          32         32     40     622.5 KB
  call-time               31          32         32     40     622.5 KB
  state-write              9          10         17     56     481.7 KB
```

`prompt msgs` is what the model received on the last call. `state msgs` is what
the latest checkpoint holds. `peak msgs` is the largest list any checkpoint in
the thread still holds.

Three readings.

**Call-time trimming is free and does nothing.** Byte-identical to the
untrimmed run — the small residual across repeat runs (±40 B, ~0.006%) is
`channel_versions`, whose strings carry a random suffix. `ClearToolUsesEdit`
replaced old tool results with a placeholder in the prompt; every original
`ToolMessage` is still in the checkpoint, verbatim. Note `prompt msgs` does not
move either: the edit rewrites content, it does not drop messages.

**State-writing compaction moves fewer bytes than it looks like it should.**
State holds 3.2x fewer messages. Stored bytes fall 1.3x.

**Compaction costs supersteps.** 56 checkpoints against 40. Summarization is a
node — `SummarizationMiddleware.before_model` in the compiled graph — so it adds
one superstep per model call, 16 over the run. `ContextEditingMiddleware` adds
no node.

## Why the bytes lag the message count

Four reasons, all the same reason.

**Old checkpoints are immutable.** `RemoveMessage` removes from the value the
*next* checkpoint writes. It rewrites nothing already on disk. `peak msgs` 17
against `state msgs` 10 is that: the thread still carries the pre-compaction
list. The eraser is `delete_thread`, not the reducer.

**The payload was durable before compaction could see it.** A tool result is
state the moment the tool returns. It lands in `writes` for that superstep and
in the next checkpoint's `channel_values`. Compaction runs on the following
model call, at the earliest.

**Snapshots are full.** Every superstep restores every live channel; sqlite
inlines `channel_values` in the checkpoint row. Compaction shrinks the
per-superstep copy from the turn it fires onward. Forward-only leverage — it
bends the curve, it does not reclaim.

**The summary is itself state.** A `HumanMessage` on `messages`, rewritten in
full on every superstep that writes the channel.

## Gotcha: `REMOVE_ALL_MESSAGES` is not handled by the delta reducer

`_messages_delta_reducer` — the batch reducer for `DeltaChannel`, see
[`delta-channel.md`](delta-channel.md) — states the gap in its own docstring.
Reproduction, same state and same write through both reducers:

```
delta   : [('1', 'a'), ('2', 'b'), ('s', 'summary')]
add_msgs: [('s', 'summary')]
```

The sentinel id is not in the index, so the tombstone branch drops it silently.
Old messages survive, the summary is appended beside them, and the prompt now
carries both. `SummarizationMiddleware` on a `DeltaChannel`-annotated `messages`
key is a silent no-op that grows the list. deepagents ships its own reducer copy
that does handle the sentinel — and does not write `messages` from compaction
anyway.

## If the goal is stored bytes

Trimming is a prompt-token lever. Only one of the three placements touches
storage at all, and that one is forward-only and costs supersteps.

The levers that move stored bytes are in
[`checkpoint-growth.md`](checkpoint-growth.md): checkpoint the handle rather
than the payload, own the state schema, bound what accumulates, and decide
retention. Compaction is not on that list.

The reverse also holds. A thread can be well under the context window and still
be a checkpointing problem — the 9.4 MB row dump in `checkpoint-growth.md`
never reached a model.
