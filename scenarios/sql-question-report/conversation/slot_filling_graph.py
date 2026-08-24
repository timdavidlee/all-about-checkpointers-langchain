"""Third variant. Explicit StateGraph that survives follow-up questions.

The DAG in ../dag/ already spans turns — `turns` accumulates because the
checkpointer restores it. What it cannot do is resolve a reference. "What about
just the west?" has no meaning to a planner that sees one question at a time.

The agent variant gets this free: the model reads the whole transcript, so the
referent is right there in the message list. It pays for it in bytes (see the
growth section of the scenario README).

This variant buys the same behavior with a slot table. `focus` holds the last
value seen for each dimension a question can bind to. A follow-up states the
slots it changes; the rest inherit. Classic dialogue-state filling, and the
whole conversational memory is four keys.

Pseudo, not real. See the limits at the bottom of this file.

Deps: langgraph, langgraph-checkpoint-sqlite. Verified against langgraph 1.2.11.
"""

from __future__ import annotations

import operator
import re
import sys
from pathlib import Path
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db

REGIONS = ("west", "east", "north", "south")
PRODUCTS = ("widget", "gadget", "doohickey", "sprocket", "flange")

# metric keyword -> (SQL aggregate, output column name)
METRICS = {
    "sales": ("ROUND(SUM(amount), 2)", "total"),
    "revenue": ("ROUND(SUM(amount), 2)", "total"),
    "average": ("ROUND(AVG(amount), 2)", "avg_amount"),
    "count": ("COUNT(*)", "orders"),
    "orders": ("COUNT(*)", "orders"),
}

# dimension keyword -> column to group by. None means no grouping, one row out.
DIMENSIONS = {
    "region": "region",
    "product": "product",
    "products": "product",
    "month": "substr(order_date, 1, 7)",
}


class Focus(TypedDict, total=False):
    """The conversation, compressed. Every slot a follow-up can bind to."""

    metric: str
    dimension: str | None
    region: str | None
    product: str | None
    year: str | None


BASE_FOCUS: Focus = {
    "metric": "sales",
    "dimension": None,
    "region": None,
    "product": None,
    "year": None,
}


class Digest(TypedDict):
    """One past turn, without its rows. Bounded by design."""

    question: str
    sql: str
    row_count: int


class State(TypedDict, total=False):
    question: str
    db_path: str
    # Overwritten every turn, so the channel never grows.
    focus: Focus
    stated: list[str]
    sql: str
    columns: list[str]
    rows: list[list]
    # Reducer channel, but it holds digests — no result rows. A hundred turns
    # cost kilobytes.
    digest: Annotated[list[Digest], operator.add]


def read_slots(question: str) -> dict:
    """Pull whatever slots this question states outright. Absent != null.

    Returns only keys the question actually mentioned. The merge in `resolve`
    depends on that distinction — a missing key inherits, a present key wins.
    """
    q = question.lower()
    stated: dict = {}

    for word, column in DIMENSIONS.items():
        if f"by {word}" in q or f"which {word}" in q or f"what {word}" in q:
            stated["dimension"] = column
            break

    for name in REGIONS:
        if re.search(rf"\b{name}\b", q):
            stated["region"] = name
            break

    for name in PRODUCTS:
        if re.search(rf"\b{name}s?\b", q):
            stated["product"] = name
            break

    if year := re.search(r"\b(20\d{2})\b", q):
        stated["year"] = year.group(1)

    for word in METRICS:
        if re.search(rf"\b{word}\b", q):
            stated["metric"] = word
            break

    # "all regions", "every product" — an explicit widening. Distinct from
    # saying nothing, which inherits the filter.
    for word, slot in (("regions", "region"), ("products", "product")):
        if f"all {word}" in q or f"every {word[:-1]}" in q:
            stated[slot] = None

    return stated


def resolve(state: State) -> dict:
    """Merge stated slots over remembered ones. This is the whole trick.

    Everything the question did not mention carries forward from the previous
    turn — which the checkpointer restored before this node ran.
    """
    remembered: Focus = state.get("focus") or dict(BASE_FOCUS)
    stated = read_slots(state["question"])
    return {"focus": {**remembered, **stated}, "stated": sorted(stated)}


def build_sql(focus: Focus) -> str:
    """Slots -> SQL. No model. The resolution already happened."""
    agg, label = METRICS[focus.get("metric", "sales")]
    dimension = focus.get("dimension")

    select = (
        f"{dimension} AS grouped, {agg} AS {label}"
        if dimension
        else f"{agg} AS {label}"
    )
    where = []
    if region := focus.get("region"):
        where.append(f"region = '{region}'")
    if product := focus.get("product"):
        where.append(f"product = '{product}'")
    if year := focus.get("year"):
        where.append(f"order_date LIKE '{year}%'")

    sql = [f"SELECT {select}", "FROM orders"]
    if where:
        sql.append("WHERE " + " AND ".join(where))
    if dimension:
        sql.append(f"GROUP BY {dimension} ORDER BY {label} DESC")
    return "\n".join(sql)


def plan(state: State) -> dict:
    return {"sql": build_sql(state["focus"])}


def execute(state: State) -> dict:
    columns, rows = db.query(state["db_path"], state["sql"])
    return {"columns": columns, "rows": [list(r) for r in rows]}


def record(state: State) -> dict:
    """Digest only. Rows stay out of the durable log on purpose."""
    return {
        "digest": [
            {
                "question": state["question"],
                "sql": state["sql"],
                "row_count": len(state["rows"]),
            }
        ]
    }


def build_graph(checkpointer):
    g = StateGraph(State)
    g.add_node("resolve", resolve)
    g.add_node("plan", plan)
    g.add_node("execute", execute)
    g.add_node("record", record)

    g.add_edge(START, "resolve")
    g.add_edge("resolve", "plan")
    g.add_edge("plan", "execute")
    g.add_edge("execute", "record")
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer)


# Where the illusion breaks, and why "pseudo":
#
#   "compare that to last year"  — needs the previous RESULT, not the previous
#                                  question. Nothing here holds rows across turns.
#   "no, I meant east"           — reads as a new region filter, not a correction.
#                                  Undo needs checkpoint history, not slots.
#   "who approved that one?"     — unmodelled slot. A transcript would carry it;
#                                  a slot table only knows what you declared.
#
# The tradeoff is the point. Slots are bounded and inspectable, and every
# referent you support is one you designed. A transcript is unbounded and
# open-ended, and the model resolves references you never anticipated.
