"""Start with an empty checkpointer, load a serialized checkpoint, continue.

    python import_session.py "<question>"

The other restore path. `session.py` reopens the same sqlite file — shared
storage, and the saver finds the thread already there. This process never opens
that file. It builds an `InMemorySaver`, which starts empty by construction,
loads the exported envelope, `put`s it, and carries on.

Two things that proves. The checkpoint is a value, portable across processes as
bytes. And it is portable across *backends* — written by SqliteSaver, restored
into InMemorySaver, resumed by the same graph.

Deps: langgraph, langgraph-checkpoint, ormsgpack. Verified against langgraph
1.2.11.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import ormsgpack
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from session import build_graph, print_restored, print_result

BLOB_PATH = HERE / "_run" / "checkpoint.msgpack"


def decode(saver, blob: dict) -> object:
    return saver.serde.loads_typed((blob["type"], blob["payload"]))


def main() -> None:
    question = sys.argv[1]
    envelope = ormsgpack.unpackb(BLOB_PATH.read_bytes())

    saver = InMemorySaver()
    graph = build_graph(saver)
    config = {
        "configurable": {
            "thread_id": envelope["thread_id"],
            "checkpoint_ns": envelope["checkpoint_ns"],
        }
    }

    print(f"  pid      {os.getpid()}")
    print("  saver    InMemorySaver, constructed empty — no sqlite file opened")

    cold = graph.get_state(config)
    print(f"  cold     get_state -> {cold.values or 'nothing'}")

    checkpoint = decode(saver, envelope["checkpoint"])
    metadata = decode(saver, envelope["metadata"])

    # `put` takes the PARENT config and returns the config naming what it wrote.
    # `new_versions` decides which channel values get stored; passing the whole
    # version map rehydrates every channel rather than a delta.
    parent = {
        "configurable": {
            "thread_id": envelope["thread_id"],
            "checkpoint_ns": envelope["checkpoint_ns"],
            "checkpoint_id": envelope["parent_checkpoint_id"],
        }
    }
    written = saver.put(parent, checkpoint, metadata, checkpoint["channel_versions"])

    print(f"  loaded   {BLOB_PATH.relative_to(HERE)}")
    print(f"           id ...{written['configurable']['checkpoint_id'][-8:]}")

    warm = graph.get_state(config)
    print(f"  warm     get_state -> {warm.values.get('turns', 0)} turn(s)")
    print_restored(warm.values)

    # The pronoun in this question names nothing in the process. It resolves
    # against rows that arrived as bytes.
    print(f'  asking   "{question}"')
    result = graph.invoke({"messages": [HumanMessage(question)]}, config)
    print_result(result)
    print(f"  now      {result['turns']} turn(s), {len(result['messages'])} messages")

    print("  process exits — this saver was memory only, turn 2 is gone with it")


if __name__ == "__main__":
    main()
